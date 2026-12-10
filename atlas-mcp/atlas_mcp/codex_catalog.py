"""Read the current Codex chat catalog and each selected checkout's Git worktrees."""

from pathlib import Path

from . import ServiceError
from .catalog import CatalogProcess, GitWorktrees, selected_worktree


_UNAVAILABLE = "无法读取 Codex 聊天，请稍后重试。"
_CHAT_UNAVAILABLE = "所选 Codex 聊天已不可用，请重新选择。"


class CodexCatalog:
    def __init__(self, executable, git):
        self._process = CatalogProcess(
            [str(executable), "app-server", "--listen", "stdio://"], self._initialize, _UNAVAILABLE,
        )
        self._git = GitWorktrees(git)

    @staticmethod
    def _initialize(process):
        process.exchange("initialize", {
            "clientInfo": {"name": "modot-atlas-catalog", "title": "Modot Atlas", "version": "1"},
        })
        process.send({"method": "initialized", "params": {}})

    def close(self):
        self._process.close()

    def _thread_page(self, **options):
        return self._process.request("thread/list", {
            "currentAccountOnly": True, "useStateDbOnly": True, **options,
        })

    def list_threads(self, cursor=None):
        params = {"limit": 25, "sortKey": "updated_at"}
        if cursor is not None:
            params["cursor"] = cursor
        page = self._thread_page(**params)
        return {
            "threads": [
                {"id": thread["id"], "title": thread.get("name") or "未命名聊天", "cwd": thread["cwd"]}
                for thread in page.get("data", [])
                if isinstance(thread.get("id"), str) and isinstance(thread.get("cwd"), str)
            ],
            "nextCursor": page.get("nextCursor"),
        }

    def _checkout(self, thread_id):
        visible = self._thread_page(includedThreadIds=[thread_id], limit=1)
        if not any(thread.get("id") == thread_id for thread in visible.get("data", [])):
            raise ServiceError(_CHAT_UNAVAILABLE)
        result = self._process.request("thread/read", {
            "threadId": thread_id, "includeTurns": False,
        }, _CHAT_UNAVAILABLE)
        thread = result.get("thread", {})
        cwd = thread.get("cwd")
        if thread.get("id") != thread_id or not isinstance(cwd, str) or not Path(cwd).is_absolute():
            raise ServiceError("所选聊天没有可用的本机检出目录。")
        return self._git.checkout(Path(cwd))

    def list_worktrees(self, thread_id):
        checkout = self._checkout(thread_id)
        return {"worktrees": self._git.list(checkout, current=checkout)}

    def resolve_worktree(self, thread_id, worktree_id):
        checkout = self._checkout(thread_id)
        return selected_worktree(self._git.list(checkout, include_dates=False), worktree_id)
