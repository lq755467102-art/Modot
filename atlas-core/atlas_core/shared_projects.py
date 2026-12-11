"""The local Atlas project library, shared by all installed hosts."""

from __future__ import annotations

from contextlib import contextmanager, nullcontext
from datetime import datetime, timezone
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import sys
from tempfile import NamedTemporaryFile

from .boundaries import BoundaryError, is_link, project_root
from .engine import ATLAS_GRAPH_VERSION, cache_directory


_PACKAGE = "shared-graph-v1.jsonl"
_DIGEST = re.compile(r"[0-9a-f]{64}")
_UNSPECIFIED = object()


def shared_cache_root(explicit=None) -> Path:
    configured = explicit or os.environ.get("MODOT_ATLAS_SHARED_CACHE")
    if configured:
        return Path(configured).expanduser().resolve()
    if local := os.environ.get("LOCALAPPDATA"):
        base = Path(local)
    elif sys.platform == "darwin":
        base = Path.home() / "Library" / "Application Support"
    else:
        base = Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache")
    return (base / "Modot-Atlas" / "shared-cache").resolve()


@contextmanager
def write_lock(path: Path):
    """Serialize read-modify-write transactions across host processes."""
    try:
        info = path.lstat()
    except FileNotFoundError:
        pass
    else:
        if is_link(info):
            raise BoundaryError("The Atlas lock cannot be a linked file.")
    with path.open("a+b") as handle:
        if os.name == "nt":
            import msvcrt

            # Lock one byte from offset zero, even when the lock file is empty.
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_LOCK, 1)
            try:
                yield
            finally:
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl

            fcntl.flock(handle, fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(handle, fcntl.LOCK_UN)


def read_lock(path: Path):
    # Windows refuses atomic replacement while a reader has the old file open.
    # On POSIX the old descriptor continues to see the entire old generation.
    return write_lock(path) if os.name == "nt" else nullcontext()


def _project_id(path: Path) -> str:
    return sha256(os.path.normcase(str(path)).encode("utf-8")).hexdigest()


def _encode(data) -> str:
    return json.dumps(data, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _revision(content: str, branch: str) -> str:
    return sha256((content + "\n" + branch).encode("utf-8")).hexdigest()


def _project_entry(line: str, project_id: str) -> dict | None:
    try:
        entry = json.loads(line)
        if (
            not isinstance(entry, dict)
            or entry.get("id") != project_id
            or not all(isinstance(entry.get(key), str)
                       for key in ("path", "name", "branch", "host", "updatedAt", "revision"))
            or not _DIGEST.fullmatch(entry["revision"])
        ):
            return None
        path = Path(entry["path"])
        if not path.is_absolute() or _project_id(path) != project_id:
            return None
        try:
            available = _project_id(project_root(path)) == project_id
        except BoundaryError:
            available = False
        return {**entry, "available": available}
    except (OSError, TypeError, ValueError):
        return None


class SharedProjects:
    """Publish and preview a saved code graph for an actual checkout."""

    def __init__(self, cache_root=None):
        self.cache_root = shared_cache_root(cache_root)

    @staticmethod
    def project_id(root) -> str:
        return _project_id(project_root(root))

    def _path(self, project_id: str) -> Path | None:
        if not isinstance(project_id, str) or not _DIGEST.fullmatch(project_id):
            return None
        directory = self.cache_root / project_id
        try:
            if directory.resolve() != directory or is_link(directory.lstat()):
                return None
            path = directory / _PACKAGE
            if is_link(path.lstat()):
                return None
        except (OSError, RuntimeError):
            return None
        return path

    def _load(self, project_id: str, *, with_graph=False) -> dict | None:
        path = self._path(project_id)
        if path is None:
            return None
        with read_lock(path.parent / "shared-graph.lock"):
            return self._read_path(path, project_id, with_graph=with_graph)

    @staticmethod
    def _read_path(path: Path, project_id: str, *, with_graph=False) -> dict | None:
        try:
            with path.open(encoding="utf-8") as handle:
                header = handle.readline()
                content = handle.readline().rstrip("\n") if with_graph else ""
            entry = _project_entry(header, project_id)
            if entry is None or not with_graph:
                return entry
            graph = json.loads(content)
            if (
                not isinstance(graph, dict) or graph.get("version") != ATLAS_GRAPH_VERSION
                or not isinstance(graph.get("overview"), dict) or not isinstance(graph.get("symbols"), dict)
                or _revision(content, entry["branch"]) != entry["revision"]
            ):
                return None
            return {"project": entry, "graph": graph}
        except (OSError, ValueError):
            return None

    def list_projects(self) -> list[dict]:
        entries = (
            self.metadata(path.parent.name)
            for path in self.cache_root.glob(f"*/{_PACKAGE}")
        )
        return sorted((entry for entry in entries if entry), key=lambda entry: entry["updatedAt"], reverse=True)

    def prune_unavailable(self) -> dict[str, int]:
        """Remove cached graph packages whose original checkout directory no longer exists."""
        removed = 0
        for package_path in list(self.cache_root.glob(f"*/{_PACKAGE}")):
            project_id = package_path.parent.name
            path = self._path(project_id)
            if path is None:
                continue
            # Another host may already be waiting to open this same lock.
            with write_lock(path.parent / "shared-graph.lock"):
                entry = self._read_path(path, project_id)
                if entry is None or entry["available"]:
                    continue
                try:
                    path.unlink()
                except OSError:
                    continue
                removed += 1
        return {"removed": removed, "remaining": len(self.list_projects())}

    def metadata(self, project_id: str) -> dict | None:
        return self._load(project_id)

    def read(self, project_id: str) -> dict | None:
        return self._load(project_id, with_graph=True)

    def publish(
        self, root, graph: dict, *, host: str, branch: str = "", annotation_signature=_UNSPECIFIED,
    ) -> dict | None:
        """Save a graph, or return None if its source annotations have since changed."""
        root = project_root(root)
        if (
            graph.get("version") != ATLAS_GRAPH_VERSION
            or not isinstance(graph.get("overview"), dict) or not isinstance(graph.get("symbols"), dict)
        ):
            raise ValueError("Atlas requires a complete graph of the current format.")
        scope = graph.get("scope") or {}
        payload = {
            "version": graph["version"],
            "scope": {
                "projectRoot": str(root),
                "baseRevision": scope.get("baseRevision"),
                "headRevision": scope.get("headRevision"),
            },
            "overview": graph["overview"],
            "symbols": graph["symbols"],
        }
        for field in ("hasGit", "gitChangeCount"):
            if field in graph:
                payload[field] = graph[field]
        content = _encode(payload)
        revision = _revision(content, branch)
        project_id = _project_id(root)
        directory = cache_directory(root, self.cache_root)
        path = directory / _PACKAGE
        with write_lock(directory / "shared-graph.lock"):
            if annotation_signature is not _UNSPECIFIED:
                from .annotations import AnnotationStore

                if AnnotationStore(root, self.cache_root).disk_signature() != annotation_signature:
                    return None
            if self._path(project_id) is not None:
                if (current := self._read_path(path, project_id)) and current["revision"] == revision:
                    return current
            elif path.exists() or path.is_symlink():
                raise BoundaryError("The shared Atlas graph cannot be a linked file.")
            entry = {
                "id": project_id,
                "path": str(root),
                "name": root.name,
                "branch": branch,
                "host": host,
                "updatedAt": datetime.now(timezone.utc).isoformat(),
                "revision": revision,
            }
            temporary = None
            try:
                with NamedTemporaryFile(mode="w", dir=directory, encoding="utf-8", delete=False) as handle:
                    temporary = Path(handle.name)
                    handle.write(_encode(entry) + "\n" + content + "\n")
                temporary.replace(path)
            finally:
                if temporary is not None:
                    temporary.unlink(missing_ok=True)
        return {**entry, "available": True}
