"""Read-only stdio and Git lookup shared by the desktop chat pickers."""

from hashlib import sha256
import json
import os
from pathlib import Path
from queue import Empty, Queue
import subprocess
from threading import Lock, Thread
from time import monotonic

from . import ServiceError
from .git_cli import run_git


_REQUEST_TIMEOUT = 20
_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def _read_responses(stream, responses):
    try:
        for line in stream:
            try:
                message = json.loads(line)
            except ValueError:
                continue
            if isinstance(message, dict) and "id" in message:
                responses.put(message)
    except (OSError, ValueError):
        pass
    finally:
        responses.put(None)


class CatalogProcess:
    """Call a host's metadata methods without executing requests sent back by that host."""

    def __init__(self, command, initialize, unavailable, *, envelope=None):
        self._command = command
        self._initialize = initialize
        self._unavailable = unavailable
        self._envelope = envelope or {}
        self._process = None
        self._reader = None
        self._responses = None
        self._request_id = 0
        self._lock = Lock()

    def _start(self):
        self._process = subprocess.Popen(
            self._command, cwd=Path.home(), stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL, text=True, encoding="utf-8", creationflags=_NO_WINDOW,
        )
        self._responses = Queue()
        self._reader = Thread(
            target=_read_responses, args=(self._process.stdout, self._responses),
            name="atlas-chat-catalog", daemon=True,
        )
        self._reader.start()
        try:
            self._initialize(self)
        except (OSError, Empty, ServiceError):
            self._close()
            raise

    def send(self, payload):
        self._process.stdin.write(json.dumps({**self._envelope, **payload}, ensure_ascii=False) + "\n")
        self._process.stdin.flush()

    def exchange(self, method, params, error=None):
        self._request_id += 1
        request_id = self._request_id
        self.send({"id": request_id, "method": method, "params": params})
        deadline = monotonic() + _REQUEST_TIMEOUT
        while True:
            response = self._responses.get(timeout=max(0, deadline - monotonic()))
            if response is None:
                raise OSError("Chat catalog closed its output")
            if "method" in response:
                self.send({"id": response["id"], "error": {
                    "code": -32601, "message": "Atlas only reads the chat catalog.",
                }})
            elif response["id"] == request_id:
                result = response.get("result")
                if not isinstance(result, dict):
                    raise ServiceError(error or self._unavailable)
                return result

    def request(self, method, params, error=None):
        with self._lock:
            try:
                if self._process is None or self._process.poll() is not None:
                    self._close()
                    self._start()
                return self.exchange(method, params, error)
            except (OSError, Empty):
                self._close()
                raise ServiceError(self._unavailable) from None

    def _close(self):
        process, reader = self._process, self._reader
        self._process = self._reader = self._responses = None
        if process is None:
            return
        try:
            process.stdin.close()
        except OSError:
            pass
        try:
            process.wait(timeout=2)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()
        if reader is not None:
            reader.join()
        process.stdout.close()

    def close(self):
        with self._lock:
            self._close()


class GitWorktrees:
    def __init__(self, git):
        self.git = str(git)

    def _output(self, directory, *args):
        # The chat or explicit repository mapping determines the checkout, even inside a Git shell.
        try:
            result = run_git(self.git, directory, *args, timeout=_REQUEST_TIMEOUT)
            if result.returncode == 0:
                return result.stdout.decode("utf-8")
        except (ServiceError, UnicodeError, ValueError):
            pass
        raise ServiceError("无法读取所选检出目录的 Git 工作树。")

    @staticmethod
    def _existing_root(location):
        try:
            path = Path(location)
            if not path.is_absolute():
                raise ValueError("Git worktree root must be absolute")
            root = path.resolve(strict=True)
            if root.is_dir():
                return root
        except (OSError, RuntimeError, ValueError):
            pass
        raise ServiceError("所选 Git 工作树目录已不可用，请重新选择。")

    def checkout(self, directory):
        root = self._output(directory, "rev-parse", "--show-toplevel")
        return self._existing_root(root.rstrip("\r\n"))

    def list(self, checkout, *, current=None, include_dates=True, only=None):
        records = self._output(checkout, "worktree", "list", "--porcelain", "-z")
        worktrees = []
        for record in records.split("\0\0"):
            fields = {}
            for field in record.split("\0"):
                key, _, value = field.partition(" ")
                fields[key] = value
            if "worktree" not in fields or "bare" in fields or "prunable" in fields:
                continue
            try:
                root = self._existing_root(fields["worktree"])
            except ServiceError:
                continue
            if only is not None and root != only:
                continue
            path = str(root)
            worktrees.append({
                "id": sha256(os.path.normcase(path).encode("utf-8")).hexdigest(),
                "path": path, "branch": fields.get("branch", "").removeprefix("refs/heads/") or None,
                "current": root == current,
                "head": fields.get("HEAD"),
            })
        if include_dates:
            self._dates(checkout, worktrees)
        return sort_worktrees(worktrees)

    def _dates(self, checkout, worktrees):
        heads = {tree["head"] for tree in worktrees if tree["head"] and tree["head"].strip("0")}
        committed_at = {}
        if heads:
            try:
                lines = self._output(checkout, "log", "--no-walk", "--no-show-signature",
                                     "--format=%H %ct", *sorted(heads), "--")
            except ServiceError:
                lines = ""
            for line in lines.splitlines():
                head, _, timestamp = line.partition(" ")
                if head in heads and timestamp.isdecimal():
                    committed_at[head] = int(timestamp)
        for tree in worktrees:
            tree["committedAt"] = committed_at.get(tree.pop("head"))


def sort_worktrees(worktrees):
    return sorted(worktrees, key=lambda tree: (not tree["current"], -(tree.get("committedAt") or 0), tree["path"]))


def selected_worktree(worktrees, worktree_id):
    for worktree in worktrees:
        if worktree["id"] == worktree_id:
            return Path(worktree["path"])
    raise ServiceError("所选工作树已不可用，请刷新后重新选择。")
