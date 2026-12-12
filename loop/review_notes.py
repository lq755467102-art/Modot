"""Optional audit metadata in the existing final reply."""

# 主要引用方包括 `loop.py` 和 `scoped_roles.py`。

import json
import re

from .evidence_redaction import redact

START = "<harness-review-notes>"
END = "</harness-review-notes>"
INSTRUCTION = (
    "\n最终公开回复后，可以另起一行附上供工具审查使用的短摘要。只在收尾时附加，"
    "最多两条，每条用自然语言说明做了什么、实际结果或未能核对的事项，"
    "actions 使用工具回执中的真实 actionId。只引用本轮记录，不推断未完成的验证。"
    "测试者说明自己的实际检查，回查别人的记录时明确说是回查。"
    "格式为 " + START + '[{"text":"说明","actions":["动作ID"]}]' + END
)
ACTION = re.compile(r"[A-Za-z0-9_-]{1,128}")


def normalize(items):
    if not isinstance(items, list):
        return []
    result = []
    for item in items[:2]:
        if not isinstance(item, dict):
            continue
        text, refs = item.get("text"), item.get("actions")
        if (not isinstance(text, str) or not text.strip() or not isinstance(refs, list)
                or len(refs) > 8 or any(not isinstance(ref, str) or not ACTION.fullmatch(ref) for ref in refs)):
            continue
        result.append(dict(text=redact(" ".join(text.split())[:320]), actions=list(dict.fromkeys(refs))))
    return result


def _unfenced_start_indices(text):
    """Return character offsets of START markers that lie outside Markdown fenced code blocks."""
    indices = []
    fence = None
    offset = 0
    for line in text.splitlines(keepends=True):
        stripped = line.rstrip("\r\n")
        marker = re.match(r"^ {0,3}(`{3,}|~{3,})(.*)$", stripped)
        if marker:
            token, rest = marker.groups()
            if fence is None:
                fence = token
            elif token[0] == fence[0] and len(token) >= len(fence) and not rest.strip():
                fence = None
        elif fence is None:
            pos = line.find(START)
            while pos >= 0:
                indices.append(offset + pos)
                pos = line.find(START, pos + len(START))
        offset += len(line)
    return indices


def split(text):
    raw = text or ""
    starts = _unfenced_start_indices(raw)
    if not starts:
        return raw, []
    idx = starts[-1]
    public = raw[:idx]
    tail = raw[idx + len(START):]
    payload, closed, trailing = tail.partition(END)
    if not closed:
        # Unfinished trailing marker at the very end of the reply (no prose after it): strip marker fragment.
        if "\n\n" not in tail and len(tail) <= 4096:
            return public.rstrip(), []
        return raw, []
    if trailing.strip() or len(payload) > 4096:
        return raw, []
    try:
        return public.rstrip(), normalize(json.loads(payload))
    except (ValueError, RecursionError):
        return public.rstrip(), []


class PublicStream:
    """Hold only a possible marker prefix outside fenced code blocks, while always hiding internal protocol markers."""

    def __init__(self, forward, *, private_start=()):
        self.forward = forward
        self.private_markers = tuple(private_start)
        self.markers = (START, *self.private_markers)
        self.pending = ""
        self.private = False
        self._fence = None
        self._line = ""

    def _update_fence(self, complete_line):
        stripped = complete_line.rstrip("\r\n")
        marker = re.match(r"^ {0,3}(`{3,}|~{3,})(.*)$", stripped)
        if not marker:
            return
        token, rest = marker.groups()
        if self._fence is None:
            self._fence = token
        elif token[0] == self._fence[0] and len(token) >= len(self._fence) and not rest.strip():
            self._fence = None

    def _active_markers(self):
        # G3：代码围栏内允许字面 <harness-review-notes> 示例实时流式输出，
        # 但内部角色通道标记（如 reviewer 的 <harness-review-verdict>）即使在未闭合代码围栏内也必须始终拦截隐藏。
        return self.private_markers if self._fence is not None else self.markers

    def add(self, kind, value):
        if kind == 'interrupted':
            self.pending = ''
            self.private = False
            self._fence = None
            self._line = ''
            self.forward(kind, value)
            return
        if kind != "text" or not isinstance(value, str):
            self.forward(kind, value)
            return
        if self.private:
            return
        text = self.pending + value
        self.pending = ""
        emit_parts = []
        pos = 0
        n = len(text)
        while pos < n:
            nl = text.find("\n", pos)
            active = self._active_markers()
            if nl >= 0:
                piece = text[pos:nl + 1]
                pos = nl + 1
                full_line = self._line + piece
                starts = [idx for marker in active if (idx := piece.find(marker)) >= 0]
                if starts:
                    self.private = True
                    head = piece[:min(starts)]
                    if head:
                        emit_parts.append(head)
                    break
                emit_parts.append(piece)
                self._update_fence(full_line)
                self._line = ""
            else:
                piece = text[pos:]
                pos = n
                starts = [idx for marker in active if (idx := piece.find(marker)) >= 0]
                if starts:
                    self.private = True
                    head = piece[:min(starts)]
                    if head:
                        emit_parts.append(head)
                    break
                hold = 0
                if active:
                    limit = min(len(piece), max(map(len, active)) - 1)
                    for length in range(limit, 0, -1):
                        if any(marker.startswith(piece[-length:]) for marker in active):
                            hold = length
                            break
                if hold:
                    self.pending = piece[-hold:]
                    emitted = piece[:-hold]
                else:
                    emitted = piece
                if emitted:
                    emit_parts.append(emitted)
                    self._line += emitted
        out = "".join(emit_parts)
        if out:
            self.forward(kind, out)

    def flush(self):
        if self.pending:
            self.forward("text", self.pending)
            self._line += self.pending
            self.pending = ""
