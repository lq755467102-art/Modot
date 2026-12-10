"""List local Antigravity desktop chats through the official Agent Client Protocol."""

import os
from pathlib import Path
import re
from urllib.parse import unquote
from uuid import UUID

from . import ServiceError
from .antigravity_hook import worktree_ticket
from .catalog import CatalogProcess, GitWorktrees, selected_worktree, sort_worktrees


_UNAVAILABLE = "无法读取 Antigravity 聊天，请稍后重试。"
_CHAT_UNAVAILABLE = "所选 Antigravity 聊天已不可用，请重新选择。"
_NO_CHECKOUT = "这条聊天没有提供 Git 检出，且没有可选的已配置仓库。"
_ANNOTATION_FIELDS = re.compile(r'"(?:[^"\\]|\\.)*"|(?P<archived>\barchived\s*:\s*true\b)', re.DOTALL)


def _local_path(cwd):
    if not isinstance(cwd, str) or not cwd:
        return None
    # Antigravity ACP returns Windows paths such as /c%3A/Users/… .
    if os.name == "nt" and re.match(r"^/[A-Za-z](?:%3[Aa]|:)/", cwd):
        cwd = unquote(cwd[1:])
    if "\0" in cwd:
        return None
    path = Path(cwd)
    return path if path.is_absolute() else None


def _workspace_key(directory):
    return os.path.normcase(str(directory.resolve()))


class AntigravityCatalog:
    def __init__(self, executable, git, workspace_repositories=None, *, annotations=None, bindings=None):
        self._process = CatalogProcess(
            [str(executable), "acp", "--app-data-dir", "antigravity", "--disable-telemetry",
             "--include-default-customizations=false", "--log-file", os.devnull],
            self._initialize, _UNAVAILABLE, envelope={"jsonrpc": "2.0"},
        )
        self._git = GitWorktrees(git)
        self._annotations = annotations
        self._bindings = bindings
        self._workspace_repositories = {}
        for workspace, directories in (workspace_repositories or {}).items():
            workspace = Path(workspace)
            repositories = tuple(Path(directory) for directory in directories)
            if not workspace.is_absolute() or any(not path.is_absolute() for path in repositories):
                raise ValueError("Antigravity workspace and configured repositories must be absolute.")
            self._workspace_repositories[_workspace_key(workspace)] = repositories

    @staticmethod
    def _initialize(process):
        result = process.exchange("initialize", {
            "protocolVersion": 1, "clientCapabilities": {},
            "clientInfo": {"name": "modot-atlas-catalog", "title": "Modot Atlas", "version": "1"},
        })
        capabilities = result.get("agentCapabilities", {}).get("sessionCapabilities", {})
        if "list" not in capabilities:
            raise ServiceError("当前 Antigravity CLI 没有提供聊天列表。")

    def close(self):
        self._process.close()

    def _archived(self, session_id):
        if self._annotations is None:
            return False
        try:
            key = str(UUID(session_id))
            annotation = (self._annotations / (key + ".pbtxt")).read_text(encoding="utf-8")
        except (OSError, ValueError):
            return False
        return any(field.lastgroup == "archived" for field in _ANNOTATION_FIELDS.finditer(annotation))

    def list_threads(self, cursor=None):
        page = self._process.request("session/list", {"cursor": cursor} if cursor is not None else {})
        rows = []
        for session in page.get("sessions", []):
            if not isinstance(session, dict) or not isinstance(session.get("sessionId"), str):
                continue
            if self._archived(session["sessionId"]):
                continue
            directory = _local_path(session.get("cwd"))
            rows.append({
                "id": session["sessionId"], "title": session.get("title") or "未命名聊天",
                "cwd": str(directory) if directory is not None else "", "updatedAt": session.get("updatedAt"),
            })
        return {"threads": rows, "nextCursor": page.get("nextCursor")}

    def _chat_directory(self, thread_id):
        cursor = None
        seen_cursors = set()
        while True:
            page = self.list_threads(cursor)
            for thread in page["threads"]:
                if thread["id"] == thread_id:
                    return _local_path(thread["cwd"])
            cursor = page["nextCursor"]
            if not isinstance(cursor, str) or not cursor or cursor in seen_cursors:
                raise ServiceError(_CHAT_UNAVAILABLE)
            seen_cursors.add(cursor)

    def _worktrees(self, thread_id, *, include_dates):
        directory = self._chat_directory(thread_id)
        if directory is None:
            return []
        try:
            checkout = self._git.checkout(directory)
        except ServiceError:
            checkout = None
        if checkout is not None:
            return self._git.list(checkout, current=checkout, include_dates=include_dates)
        listed = {}
        configured = self._workspace_repositories.get(_workspace_key(directory))
        if configured is not None:
            candidates = configured
        else:
            from .session import _discover_nested_repos
            candidates = tuple(_discover_nested_repos(directory, self._git.git, max_depth=3))
        for repository in candidates:
            try:
                root = self._git.checkout(repository)
                if _workspace_key(root) != _workspace_key(repository):
                    continue
                choices = self._git.list(root, include_dates=include_dates, only=root)
            except ServiceError:
                continue
            for choice in choices:
                listed[choice["id"]] = choice
        return sort_worktrees(listed.values())

    def _remembered(self, thread_id, worktrees):
        if self._bindings is None:
            return None
        opened = []
        for tree in worktrees:
            binding = self._bindings / (worktree_ticket(thread_id, tree["path"]) + ".json")
            try:
                opened.append((binding.stat().st_mtime_ns, tree["id"]))
            except OSError:
                continue
        return max(opened)[1] if opened else None

    def list_worktrees(self, thread_id):
        worktrees = self._worktrees(thread_id, include_dates=True)
        if not worktrees:
            return {"worktrees": [], "notice": _NO_CHECKOUT}
        if not any(tree["current"] for tree in worktrees):
            remembered = self._remembered(thread_id, worktrees)
            for tree in worktrees:
                if tree["id"] == remembered:
                    tree["remembered"] = True
                    break
        return {"worktrees": worktrees}

    def resolve_worktree(self, thread_id, worktree_id):
        return selected_worktree(self._worktrees(thread_id, include_dates=False), worktree_id)
