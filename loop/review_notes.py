"""Optional audit metadata in the existing final reply."""

# 主循环提取尾注，交付与会话进度读取公开正文。

import json
import re

from .evidence_redaction import redact

START = "<harness-review-notes>"
END = "</harness-review-notes>"
# 实际回复有时会把首尾的 harness 都少写一个 s。只识别这对标签，不模糊匹配用户的 XML。
_SHORT_START = "<harnes-review-notes>"
_SHORT_END = "</harnes-review-notes>"
_MAX_PAYLOAD = 4096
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


def _marker_positions(piece, marker, prefix=""):
    """流式和定稿共用。prefix 是当前行之前已显示的部分，可能包含行内代码的起始反引号。"""
    pos = piece.find(marker)
    while pos >= 0:
        before = prefix + piece[:pos]
        if before.startswith(("    ", "\t")):
            return
        ticks = None
        for token in re.findall(r"`+", before):
            if ticks is None:
                ticks = token
            elif ticks == token:
                ticks = None
        if ticks is None:
            yield pos
        pos = piece.find(marker, pos + len(marker))


def _unfenced_start_indices(text, start):
    """Return character offsets of the requested marker outside Markdown fenced code blocks."""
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
            indices.extend(offset + pos for pos in _marker_positions(line, start))
        offset += len(line)
    return indices


def split(text):
    raw = text or ""
    short = _SHORT_START in raw and raw.rstrip().endswith(_SHORT_END)
    start, end = (_SHORT_START, _SHORT_END) if short else (START, END)
    if start not in raw:
        return raw, []
    starts = _unfenced_start_indices(raw, start)
    if not starts:
        return raw, []
    idx = starts[-1]
    public = raw[:idx]
    tail = raw[idx + len(start):]
    payload, closed, trailing = tail.partition(end)
    if not closed:
        # Unfinished trailing marker at the very end of the reply (no prose after it): strip marker fragment.
        if "\n\n" not in tail and len(tail) <= _MAX_PAYLOAD:
            return public.rstrip(), []
        return raw, []
    if trailing.strip() or len(payload) > _MAX_PAYLOAD:
        return raw, []
    try:
        items = json.loads(payload)
        notes = normalize(items)
    except (ValueError, RecursionError):
        return (raw if short else public.rstrip()), []
    if short and (not notes or len(notes) != len(items)):
        return raw, []
    return public.rstrip(), notes


def _possible_short_trailer(suffix):
    """错拼标签还可能是正文。只暂留可能构成尾注的片段，有后文或结构不符就恢复显示。"""
    payload = suffix[len(_SHORT_START):]
    if _SHORT_END in payload:
        public, notes = split(suffix)
        return not public and bool(notes)
    return (len(payload) <= _MAX_PAYLOAD + len(_SHORT_END)
            and (not payload.strip() or payload.lstrip().startswith("[")))


class PublicStream:
    """只在代码块外识别审查尾注，保留用户要看的代码示例。"""

    def __init__(self, forward):
        self.forward = forward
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
            active = () if self._fence is not None else (START, _SHORT_START)
            piece = text[pos:nl + 1] if nl >= 0 else text[pos:]
            first = min((idx for marker in active
                         for idx in _marker_positions(piece, marker, self._line)), default=None)
            if first is not None:
                emit_parts.append(piece[:first])
                if piece.startswith(_SHORT_START, first):
                    self._line += piece[:first]
                    suffix = text[pos + first:]
                    if _possible_short_trailer(suffix):
                        self.pending = suffix
                        break
                    emit_parts.append(_SHORT_START)
                    self._line += _SHORT_START
                    pos += first + len(_SHORT_START)
                    continue
                self.private = True
                break
            if nl >= 0:
                pos = nl + 1
                full_line = self._line + piece
                emit_parts.append(piece)
                self._update_fence(full_line)
                self._line = ""
            else:
                pos = n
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
        if self.pending.startswith(_SHORT_START):
            self.pending, _ = split(self.pending)
        if self.pending:
            self.forward("text", self.pending)
            self._line += self.pending
            self.pending = ""
