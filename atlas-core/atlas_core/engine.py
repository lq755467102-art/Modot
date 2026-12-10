"""Build deterministic snapshots from approved source files and Git trees."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import suppress
from dataclasses import dataclass
from hashlib import sha256
from io import BytesIO
import json
import os
from pathlib import Path
import stat
import subprocess
import tempfile
import tokenize

from .boundaries import (
    BoundaryError, CONFIG_NAME, checked_path, is_excluded, is_link, load_boundaries,
    module_for, open_source, parse_boundaries, project_path_parts, project_root,
)
from .contracts import ATLAS_SCHEMA_VERSION, validate_atlas
from .python_extractor import PythonExtractor


_TS = frozenset({".ts", ".tsx", ".js", ".jsx", ".mts", ".cts", ".mjs", ".cjs"})
_CALL_EDGES = frozenset({"call", "jsx", "route", "tool"})
_KNOWN_BINARY_SUFFIXES = frozenset({
    # Images and audio/video containers. The textual .svg and code .ts/.mts stay in scope.
    ".avif", ".bmp", ".gif", ".heic", ".heif", ".ico", ".jpeg", ".jpg", ".png", ".psd",
    ".tif", ".tiff", ".webp",
    ".aac", ".aiff", ".avi", ".flac", ".m2ts", ".m4a", ".m4v", ".mkv", ".mov",
    ".mp3", ".mp4", ".ogg", ".opus", ".wav", ".webm", ".wma", ".wmv",
    # Archives, databases, packaged documents, compiled files, and fonts.
    ".7z", ".bz2", ".gz", ".jar", ".rar", ".tar", ".xz", ".zip",
    ".accdb", ".db", ".mdb", ".sqlite", ".sqlite3",
    ".doc", ".docx", ".odp", ".ods", ".odt", ".pdf", ".ppt", ".pptx", ".xls", ".xlsx",
    ".a", ".bin", ".class", ".dll", ".dylib", ".exe", ".lib", ".o", ".pyc", ".pyd", ".so",
    ".otf", ".ttf", ".woff", ".woff2",
})


def _known_binary(path):
    return Path(path).suffix.casefold() in _KNOWN_BINARY_SUFFIXES


def _json(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _ordered_facts(facts, name):
    rows = [row for result in facts for row in result[name]]
    fields = {
        "edges": ("kind", "line", "path", "source", "target"),
        "unresolved": ("kind", "line", "name", "path", "reason", "source"),
    }.get(name)
    if fields is not None:
        members = set(fields)
        if all(isinstance(row, dict) and row.keys() == members and type(row["line"]) is int for row in rows):
            quote = json.encoder.encode_basestring
            try:
                # Identical JSON object layouts compare by their encoded
                # scalar values in key order. Keep JSON's escaping and decimal
                # ordering so this is the same as sorting by the full object.
                if name == "edges":
                    return tuple(sorted(rows, key=lambda r: (
                        quote(r["kind"]), str(r["line"]), quote(r["path"]),
                        quote(r["source"]), quote(r["target"]),
                    )))
                return tuple(sorted(rows, key=lambda r: (
                    quote(r["kind"]), str(r["line"]), quote(r["name"]),
                    quote(r["path"]), quote(r["reason"]), quote(r["source"]),
                )))
            except TypeError:
                pass
    return tuple(sorted(rows, key=_json))


@dataclass(frozen=True)
class ScanLimits:
    max_file_bytes: int
    max_files: int

    def __post_init__(self):
        if any(type(value) is not int or value < 1 for value in (self.max_file_bytes, self.max_files)):
            raise ValueError("Scan limits must be positive integers.")


@dataclass(frozen=True)
class Snapshot:
    project_root: str
    revision: str
    files: dict
    nodes: tuple
    edges: tuple
    unresolved: tuple
    rules: dict


class AtlasEngine:
    """Scan full snapshots or update a known snapshot from exact changed paths."""

    def __init__(self, root, cache_root, limits, *, typescript=None):
        self.root = project_root(root)
        self.cache_root = Path(cache_root).resolve()
        if self.cache_root.is_relative_to(self.root):
            raise BoundaryError("The Atlas cache must be outside the project.")
        self.limits = limits
        self.typescript = typescript
        self.python = PythonExtractor()
        self._working_sources = None
        self.files_read = ()

    def seed_python_cache(self, source, paths):
        """Reuse parse facts for same-project paths with identical source bytes."""
        if source.root != self.root:
            raise BoundaryError("Seed snapshots of the same logical project.")
        self.python.seed_cache(source.python, paths)

    def _check_count(self, count):
        if count > self.limits.max_files:
            raise BoundaryError("Project scan exceeds max_files.")

    def _walk(self, directory):
        for child in sorted(directory.iterdir()):
            relative = child.relative_to(self.root).as_posix()
            if is_excluded(relative):
                continue
            info = child.lstat()
            if is_link(info):
                # Do not descend into either an internal or escaping link.
                continue
            if stat.S_ISDIR(info.st_mode):
                # Never descend into nested git worktrees / sub-repositories inside the checkout.
                if os.path.lexists(child / ".git"):
                    continue
                yield from self._walk(checked_path(self.root, relative))
            elif stat.S_ISREG(info.st_mode) and not _known_binary(relative):
                yield relative

    def _read_source(self, path):
        with open_source(self.root, path) as stream:
            raw = stream.read(self.limits.max_file_bytes + 1)
        if len(raw) > self.limits.max_file_bytes:
            raise BoundaryError(f"Source exceeds max_file_bytes: {path}")
        return raw

    def _nested_checkout(self, relative):
        path = checked_path(self.root, relative, missing_ok=True)
        nested = None
        for parent in path.parents:
            if parent == self.root or not parent.is_relative_to(self.root):
                break
            if os.path.lexists(parent / ".git"):
                nested = parent.relative_to(self.root).as_posix()
        return nested

    def scan(self, changed_paths=None):
        """Read only changed paths unless a checkout boundary changed."""
        if changed_paths is not None:
            if self._working_sources is None:
                raise ValueError("Start with a full project scan before applying file updates.")
            changed_paths = sorted(set(changed_paths))
            # An added or removed checkout marker changes membership for the entire subtree.
            parts = [project_path_parts(path) for path in changed_paths]
            if any(len(path) > 1 and path[-1] == ".git" for path in parts):
                changed_paths = None
        rules = load_boundaries(self.root, byte_limit=self.limits.max_file_bytes)
        if changed_paths is None:
            paths = self._walk(self.root)
            sources = {}
        else:
            paths = changed_paths
            sources = self._working_sources.copy()
        reads = []
        for index, path in enumerate(paths, 1):
            if changed_paths is None:
                self._check_count(index)
            if is_excluded(path):
                continue
            if changed_paths is not None and (nested := self._nested_checkout(path)):
                prefix = nested + "/"
                sources = {name: raw for name, raw in sources.items() if not name.startswith(prefix)}
                continue
            if _known_binary(path):
                checked_path(self.root, path, missing_ok=True)
                sources.pop(path, None)
                continue
            try:
                raw = self._read_source(path)
            except FileNotFoundError:
                if changed_paths is None:
                    raise
                sources.pop(path, None)
            else:
                sources[path] = raw
                reads.append(path)
                self._check_count(len(sources))
        snapshot = self._build(sources, rules)
        self._working_sources = sources
        self.files_read = tuple(sorted(reads))
        return snapshot

    def snapshot_sources(self, sources):
        """Accept explicit in-memory snapshot bytes under the same path policy."""
        rules = self._rules_for_sources(sources)
        return self._build(sources, rules)

    def git_snapshot(self, revision, git_executable):
        """Read a Git tree without a checkout, subprocess execution of project code, or symlink reads."""
        if not isinstance(revision, str) or not revision or revision.startswith("-"):
            raise ValueError("Specify a Git commit, branch, or tree.")

        def git(*args, input=None):
            return subprocess.run(
                [os.fspath(git_executable), "-C", str(self.root), "--no-replace-objects", *args],
                input=input, stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=True,
            ).stdout

        tree = git("rev-parse", "--verify", "--end-of-options", revision + "^{tree}").decode("ascii").strip()
        selected, links = {}, []
        for record in git("ls-tree", "-rlz", tree).split(b"\0"):
            if not record:
                continue
            head, name = record.split(b"\t", 1)
            mode, kind, object_id, size = head.split()
            relative = name.decode("utf-8")
            if is_excluded(relative):
                continue
            if mode == b"120000":
                if relative == CONFIG_NAME:
                    raise BoundaryError(f"{CONFIG_NAME} is a Git symlink.")
                links.append(relative)
                continue
            if kind != b"blob" or mode not in {b"100644", b"100755"} or _known_binary(relative):
                continue
            if int(size) > self.limits.max_file_bytes:
                raise BoundaryError(f"Source exceeds max_file_bytes: {relative}")
            self._check_count(len(selected) + 1)
            selected[relative] = (object_id, int(size))
        # Read only the admitted objects, through a single Git invocation.
        requests = b"".join(object_id + b"\n" for object_id, _ in selected.values())
        blobs = BytesIO(git("cat-file", "--batch", input=requests))
        sources = {}
        for path, (object_id, size) in selected.items():
            expected = object_id + b" blob " + str(size).encode("ascii") + b"\n"
            if blobs.readline() != expected:
                raise BoundaryError(f"Git object did not match its tree entry: {path}")
            data = blobs.read(size)
            if len(data) != size or blobs.read(1) != b"\n":
                raise BoundaryError(f"Git object was incomplete: {path}")
            sources[path] = data
        return self._build(sources, self._rules_for_sources(sources, links=links))

    def _rules_for_sources(self, sources, *, links=()):
        if CONFIG_NAME not in sources:
            return parse_boundaries(None)
        raw = sources[CONFIG_NAME]
        _check_bytes(raw, CONFIG_NAME, self.limits)
        return parse_boundaries(raw, links=links)

    def _build(self, sources, rules):
        files, py_sources, ts_sources = {}, {}, {}
        count = 0
        for path, raw in sorted(sources.items()):
            if is_excluded(path) or _known_binary(path):
                continue
            _check_bytes(raw, path, self.limits)
            count += 1
            self._check_count(count)
            suffix = Path(path).suffix.lower()
            text = _source_text(raw, suffix)
            if text is None:
                continue
            files[path] = sha256(raw).hexdigest()
            if suffix == ".py":
                py_sources[path] = text
            elif suffix in _TS or Path(path).name in {"tsconfig.json", "jsconfig.json", "package.json"}:
                ts_sources[path] = text
        if py_sources and ts_sources and self.typescript is not None:
            facts = self._extract_mixed(py_sources, ts_sources)
        else:
            facts = [self.python.extract(py_sources)]
            if self.typescript is not None:
                facts.append(self.typescript.extract(ts_sources))
            elif any(Path(path).suffix.lower() in _TS for path in ts_sources):
                raise ValueError("Supply a trusted TypeScript extractor to scan TypeScript or JavaScript.")
        revision = sha256(_json(files).encode("utf-8")).hexdigest()
        kinds = {key: _ordered_facts(facts, key) for key in ("nodes", "edges", "unresolved")}
        snapshot = Snapshot(str(self.root), revision, files, rules=rules, **kinds)
        self._cache(snapshot)
        return snapshot

    def _extract_mixed(self, py_sources, ts_sources):
        # Keep the compiler pipes owned by this thread as Python parses alongside Node.
        with ThreadPoolExecutor(max_workers=1) as worker:
            python = worker.submit(self.python.extract, py_sources)
            try:
                try:
                    typescript = self.typescript.extract(ts_sources)
                except BaseException:
                    # Keep Python failures first, as in the serial path.
                    python.result()
                    raise
                return [python.result(), typescript]
            except BaseException:
                with suppress(OSError):
                    self.typescript.close()
                raise

    def _cache(self, snapshot):
        directory = cache_directory(self.root, self.cache_root)
        target = directory / (snapshot.revision + ".json")
        row = {
            "schema": ATLAS_SCHEMA_VERSION, "revision": snapshot.revision,
            "files": snapshot.files, "nodes": snapshot.nodes, "edges": snapshot.edges,
            "unresolved": snapshot.unresolved,
        }
        temporary = None
        try:
            with tempfile.NamedTemporaryFile(dir=directory, delete=False) as stream:
                temporary = Path(stream.name)
                stream.write((_json(row) + "\n").encode("utf-8"))
            temporary.replace(target)
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)


def cache_directory(root, cache_root):
    cache_root = Path(cache_root).resolve()
    project_id = sha256(os.path.normcase(str(root)).encode("utf-8")).hexdigest()
    directory = cache_root / project_id
    if cache_root.is_relative_to(root) or directory.resolve() != directory:
        raise BoundaryError("Unexpected Atlas cache location.")
    directory.mkdir(parents=True, exist_ok=True)
    return directory


def _check_bytes(raw, path, limits):
    if not isinstance(raw, bytes):
        raise TypeError("Explicit snapshot sources must contain bytes.")
    if len(raw) > limits.max_file_bytes:
        raise BoundaryError(f"Source exceeds max_file_bytes: {path}")


def _source_text(raw, suffix):
    if suffix != ".py" and raw.startswith((b"\xff\xfe", b"\xfe\xff")):
        return raw.decode("utf-16")
    if b"\0" in raw:
        return None
    if suffix == ".py":
        encoding, _ = tokenize.detect_encoding(BytesIO(raw).readline)
        return raw.decode(encoding)
    try:
        return raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        if suffix in _TS:
            raise
        return None


def _change(old, new):
    if old is None:
        return "added"
    if new is None:
        return "removed"
    return "unchanged" if old == new else "modified"


def _delta_rows(before, after, key):
    old = {key(row): row for row in before}
    new = {key(row): row for row in after}
    return [
        dict(new.get(identity, old.get(identity)), change=_change(old.get(identity), new.get(identity)))
        for identity in sorted(old.keys() | new.keys())
    ]


def _edge_delta(before, after):
    def groups(edges):
        result = {}
        for edge in sorted(edges, key=lambda row: row["line"]):
            key = (edge["path"], edge["kind"], edge["source"], edge["target"])
            result.setdefault(key, []).append(edge)
        return result

    old, new = groups(before), groups(after)
    result = []
    for key in sorted(old.keys() | new.keys()):
        old_rows = old.get(key, [])
        new_rows = new.get(key, [])
        for index in range(max(len(old_rows), len(new_rows))):
            first = old_rows[index] if index < len(old_rows) else None
            second = new_rows[index] if index < len(new_rows) else None
            result.append(dict(second or first, change=_change(first, second)))
    return result


def _blast_radius(nodes, edges):
    changed = {row["id"] for row in nodes if row["change"] != "unchanged"}
    upstream = {}
    for edge in edges:
        if edge["kind"] in _CALL_EDGES:
            upstream.setdefault(edge["target"], set()).add(edge["source"])
        if edge["change"] != "unchanged":
            changed.add(edge["source"])
    seen = changed.copy()
    frontier = changed
    result = []
    for distance in (1, 2):
        frontier = {caller for symbol in frontier for caller in upstream.get(symbol, ())} - seen
        result.extend({"symbolId": symbol, "distance": distance} for symbol in sorted(frontier))
        seen.update(frontier)
    return result


def anchor_for(symbol, snapshot):
    return {
        "path": symbol["path"], "symbolId": symbol["id"],
        "startLine": symbol["startLine"], "endLine": symbol["endLine"],
        "sha256": snapshot.files[symbol["path"]],
    }


def graph_delta(before, after, *, run_id=None, validate=True):
    """Compare two scoped snapshots using stable symbol identity and file digests."""
    if before.project_root != after.project_root:
        raise BoundaryError("Compare snapshots of the same logical project.")
    nodes = _delta_rows(before.nodes, after.nodes, lambda node: node["id"])
    edges = _edge_delta(before.edges, after.edges)
    files, groups = [], {}
    for path in sorted(before.files.keys() | after.files.keys()):
        old, new = before.files.get(path), after.files.get(path)
        change = _change(old, new)
        files.append({"path": path, "fingerprint": new or old, "change": change})
        rules = after.rules if new is not None else before.rules
        group = module_for(rules, path) or "directory:" + (path.split("/")[0] if "/" in path else ".")
        groups.setdefault(group, []).append(files[-1])
    modules = []
    for key, group in sorted(groups.items()):
        changes = {row["change"] for row in group}
        modules.append({"id": key, "paths": [row["path"] for row in group],
                        "change": next(iter(changes)) if len(changes) == 1 else "modified"})
    connected = {edge["target"] for edge in after.edges if edge["kind"] in _CALL_EDGES}
    known_entrypoints = {node["id"] for node in after.nodes if "entrypoint" in node}
    callable_kinds = {"function", "method", "class", "component"}
    orphans = sorted(
        node["id"] for node in nodes
        if node["change"] == "added" and node["exported"] and node["kind"] in callable_kinds
        and node["id"] not in connected | known_entrypoints
    )
    entrypoints = []
    for node in nodes:
        if node["change"] not in {"added", "modified"}:
            continue
        entrypoint = node.get("entrypoint")
        if entrypoint is None and node["exported"] and node["kind"] in callable_kinds:
            entrypoint = dict(kind="export", name=node["name"], signature=node.get("signature", node["name"]))
        if entrypoint:
            entrypoints.append(dict(entrypoint, id=node["id"], anchor=anchor_for(node, after), provenance="structure"))
    report = {
        "schema": ATLAS_SCHEMA_VERSION,
        "scope": {"projectRoot": after.project_root, "baseRevision": before.revision,
                  "headRevision": after.revision, "runId": run_id},
        "modules": modules,
        "codeGraph": {"nodes": nodes, "edges": edges, "files": files,
                      "blastRadius": _blast_radius(nodes, edges), "orphanSymbols": orphans,
                      "unresolved": list(after.unresolved)},
        "behaviorPlane": {"bindings": [], "steps": [], "entrypoints": entrypoints, "deliverables": []},
        "consistencyAlerts": [],
    }
    return validate_atlas(report) if validate else report
