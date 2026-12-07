"""Read the Atlas for an explicitly selected Modot conversation checkout."""

from collections import OrderedDict
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from hashlib import sha1, sha256
from io import BytesIO
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys
import tempfile
from threading import RLock

from . import baseline, change_history, change_ranges, index, leaks, project_workroom
from . import workbench as W


# This is fixed relative to the trusted backend, never to the selected project.
_BACKEND = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_BACKEND / "atlas-core"))
from atlas_core.boundaries import (  # noqa: E402
    BoundaryError, CONFIG_NAME, checked_path, is_excluded, is_link, open_source, parse_boundaries,
)
from atlas_core.engine import AtlasEngine, ScanLimits, Snapshot, _source_text  # noqa: E402
from atlas_core.ts_extractor import TypeScriptExtractionError, TypeScriptExtractor, accepts_source  # noqa: E402


_LIMITS = ScanLimits(index.MAX_FILE, change_history.MAX_FILES)
_GIT_ROUTE = frozenset((
    "GIT_DIR", "GIT_COMMON_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_OBJECT_DIRECTORY",
    "GIT_ALTERNATE_OBJECT_DIRECTORIES", "GIT_PREFIX", "GIT_NAMESPACE",
))
_JS_SUFFIXES = frozenset({".ts", ".tsx", ".mts", ".cts", ".js", ".jsx", ".mjs", ".cjs"})
_LOCK = RLock()
_WORKSPACES = OrderedDict()
_VIEWS = OrderedDict()
_MAX_WORKSPACES = 3
_MAX_VIEWS = 12


@dataclass
class _Workspace:
    engine: AtlasEngine
    runtime: tuple
    sources: dict = field(default_factory=dict)
    stamps: dict = field(default_factory=dict)
    snapshot: Snapshot | None = None
    initial: Snapshot | None = None
    base: Snapshot | None = None
    base_key: tuple | None = None
    base_ts: bool = False
    generation: int = -1


class _NativeEngine(AtlasEngine):
    def _cache(self, snapshot):
        # The live projection has one SQLite index. History already owns its
        # retained inputs, so individual graph recomputations need no disk copies.
        pass


def authority(conversation_id, resource_id, scope_revision):
    if not all(isinstance(value, str) and value for value in (conversation_id, resource_id, scope_revision)):
        raise W.Problem("atlas_scope", "请在当前会话选择代码目录后打开图谱", 400)
    selected = project_workroom.context(conversation_id)
    if selected["status"] != "ready":
        raise W.Problem("resource_denied", "当前会话无法访问此代码图谱", 403)
    if selected["scopeRevision"] != scope_revision:
        raise W.Problem("workroom_changed", "会话的代码目录范围已变化，请刷新图谱", 409)
    item = next((row for row in selected["roots"] if row["resourceId"] == resource_id), None)
    if not item:
        raise W.Problem("resource_denied", "代码目录不在当前会话范围", 403)
    path = Path(item["path"])
    try:
        canonical = path.is_absolute() and path.resolve(strict=True) == path and path.is_dir()
    except (OSError, RuntimeError, ValueError):
        canonical = False
    if not canonical:
        raise W.Problem("resource_moved", "代码目录已移动或链接目标变化", 409)
    return dict(conversationId=conversation_id, resourceId=resource_id, scopeRevision=scope_revision,
                path=str(path), projectId=(selected["project"] or {}).get("id"))


def _recheck(auth):
    current = authority(auth["conversationId"], auth["resourceId"], auth["scopeRevision"])
    if current != auth:
        raise W.Problem("workroom_changed", "会话的代码目录范围已变化，请刷新图谱", 409)


def _selected_path(root, relative, protected):
    if is_excluded(relative) or not index.atlas_allowed_path(root, relative, protected):
        return False
    return relative == CONFIG_NAME or Path(relative).suffix.casefold() == ".py" or accepts_source(relative)


def _kind_stamp(stat_result):
    return stat_result.st_dev, stat_result.st_ino, stat_result.st_size, stat_result.st_mtime_ns, stat_result.st_ctime_ns


def _paths(root, protected):
    for candidate in index._project_files(root):
        name = candidate.as_posix()
        if _selected_path(root, name, protected):
            yield name
    # An explicit boundary config is authoritative even when ignored by Git.
    try:
        (root / CONFIG_NAME).lstat()
    except FileNotFoundError:
        return
    if not _selected_path(root, CONFIG_NAME, protected):
        raise BoundaryError("atlas.boundaries.json 不属于可读取范围")
    yield CONFIG_NAME


def _read_source(root, name):
    with open_source(root, name) as stream:
        raw = stream.read(_LIMITS.max_file_bytes + 1)
    if len(raw) > _LIMITS.max_file_bytes:
        raise W.Problem("atlas_capacity", "图谱源文件超过可读取大小，请缩小对应代码目录", 413)
    return raw


def _live_sources(root, previous, stamps, pending, protected):
    sources, observed, skipped = {}, {}, False
    size = 0
    for name in sorted(set(_paths(root, protected))):
        try:
            path = checked_path(root, name)
            info = path.lstat()
            if not stat.S_ISREG(info.st_mode) or is_link(info):
                if name == CONFIG_NAME:
                    raise BoundaryError("atlas.boundaries.json 必须是普通文件")
                continue
        except FileNotFoundError:
            if name == CONFIG_NAME:
                raise BoundaryError("图谱规则在读取期间发生变化")
            continue
        except BoundaryError:
            if name == CONFIG_NAME:
                raise
            continue
        if info.st_size > _LIMITS.max_file_bytes:
            if name == CONFIG_NAME:
                raise BoundaryError("atlas.boundaries.json 超过最大可读取大小")
            skipped = True
            continue
        if len(sources) == _LIMITS.max_files or size + info.st_size > change_history.MAX_SOURCE_BYTES:
            raise W.Problem("atlas_capacity", "已选目录的图谱源码超过读取容量，请选择更小的代码目录", 413)
        observed[name] = _kind_stamp(info)
        raw = (previous[name] if observed[name] == stamps.get(name) and name not in pending
               else _read_source(root, name))
        if _kind_stamp(path.lstat()) != observed[name]:
            raise W.Problem("atlas_changed", "图谱扫描期间文件版本变化，请刷新", 409)
        size += len(raw)
        sources[name] = raw
    # Rules are checked against real link metadata even when unchanged on disk.
    parse_boundaries(sources.get(CONFIG_NAME), root=root)
    return sources, observed, skipped


def _host_runtime():
    node = os.environ.get("MODOT_ATLAS_NODE") or os.environ.get("HARNESS_ATLAS_NODE")
    compiler = os.environ.get("MODOT_ATLAS_COMPILER") or os.environ.get("HARNESS_ATLAS_TYPESCRIPT")
    mode = os.environ.get("HARNESS_ATLAS_NODE_MODE")
    desktop = _BACKEND / "desktop"
    if not compiler:
        candidates = [
            _BACKEND / "atlas-core" / "compiler" / "lib" / "typescript.js",
            desktop / "renderer-v2" / "node_modules" / "typescript" / "lib" / "typescript.js",
            desktop / "node_modules" / "typescript" / "lib" / "typescript.js",
        ]
        compiler = next((path for path in candidates if path.is_file()), None)
    if not compiler:
        from . import plugins, workroom_language
        record = workroom_language.record(plugins.state(), "typescript")
        if record["installed"] and record["enabled"]:
            directory = Path(workroom_language.runtime("typescript", record)["library"])
            expected = directory / "typescript.js"
            if expected.is_file() and expected.resolve() == expected:
                compiler = expected
    if not node:
        node = shutil.which("node")
        if not node:
            expected = desktop / "node_modules" / "electron" / "dist" / (
                "electron.exe" if os.name == "nt" else "electron")
            if expected.is_file():
                node = expected
    if not node or not compiler:
        return ()
    node, compiler = Path(node), Path(compiler)
    if compiler.is_dir():
        compiler = compiler / "typescript.js"
    if not node.is_absolute() or not compiler.is_absolute() or not node.is_file() or not compiler.is_file():
        return ()
    return node, compiler, mode, _kind_stamp(node.stat()), _kind_stamp(compiler.stat())


def _engine(root, runtime):
    extractor = TypeScriptExtractor(*runtime[:2], electron=runtime[2] == "electron") if runtime else None
    return _NativeEngine(root, index.atlas_graph_path(root).parent, _LIMITS, typescript=extractor)


def _workspace(root, runtime):
    state = _WORKSPACES.get(root)
    if state is not None and state.runtime != runtime:
        _close(_WORKSPACES.pop(root).engine)
        state = None
    if state is None:
        state = _WORKSPACES[root] = _Workspace(_engine(root, runtime), runtime)
    _WORKSPACES.move_to_end(root)
    while len(_WORKSPACES) > _MAX_WORKSPACES:
        _, expired = _WORKSPACES.popitem(last=False)
        _close(expired.engine)
    return state


def _close(engine):
    if engine.typescript is not None:
        engine.typescript.close()


def _extract(engine, sources):
    has_typescript = any(Path(path).suffix.casefold() in _JS_SUFFIXES for path in sources)
    worker = engine.typescript
    if worker is None:
        selected = {path: raw for path, raw in sources.items() if Path(path).suffix.casefold() not in _JS_SUFFIXES}
        return engine.snapshot_sources(selected), has_typescript
    if has_typescript:
        return engine.snapshot_sources(sources), False
    worker.close()
    engine.typescript = None
    try:
        return engine.snapshot_sources(sources), False
    finally:
        engine.typescript = worker


def _refresh(root, protected):
    runtime = _host_runtime()
    state = _workspace(root, runtime)
    generation, pending = index.atlas_pending(root)
    sources, stamps, skipped = _live_sources(root, state.sources, state.stamps, pending, protected)
    missing_ts = not runtime and any(Path(path).suffix.casefold() in _JS_SUFFIXES for path in sources)
    if state.snapshot is None or sources != state.sources or generation != state.generation:
        snapshot, missing_ts = _extract(state.engine, sources)
        if not index.publish_atlas_graph(root, snapshot, generation):
            raise W.Problem("atlas_changed", "图谱计算期间发生新的代码写入，请刷新", 409)
        state.sources, state.stamps, state.snapshot, state.generation = sources, stamps, snapshot, generation
    else:
        state.stamps = stamps
    return state, skipped, missing_ts


def allowed_path(root, relative):
    return (_selected_path(root, relative, baseline.read_snapshot_guard())
            and (relative == CONFIG_NAME or relative not in _ignored(root, {relative})))


def _bounded_project_bytes(root, relative, project_view):
    if project_view is None:
        return _read_source(root, relative)
    if project_view.project != root:
        raise W.Problem("resource_denied", "暂存源码不属于所选检出目录", 403)
    raw = project_view.read(relative, 0, _LIMITS.max_file_bytes + 1)
    if len(raw) > _LIMITS.max_file_bytes:
        raise W.Problem("atlas_capacity", "暂存源码超过图谱单文件容量", 413)
    return raw


def read_project_bytes(root, relative, *, project_view=None):
    if not allowed_path(root, relative):
        raise W.Problem("resource_denied", "所选图谱源码不可读取", 403)
    return _bounded_project_bytes(root, relative, project_view)


def _staged_sources(state, root, project_view, protected):
    if project_view.project != root:
        raise W.Problem("resource_denied", "暂存版本不属于所选检出目录", 403)
    verify = getattr(project_view, "verify_for_check", project_view.guard)
    with project_view.lock:
        verify()
        entries = {entry["name"]: entry["kind"] for entry in project_view.entries.values()}
        staged = {name for name, kind in entries.items() if kind == "file"
                  and _selected_path(root, name, protected)}
        staged -= _ignored(root, staged - {CONFIG_NAME})
        shadows = {name.casefold() for name, kind in entries.items() if kind in {"file", "deleted"}}
        sources = {}
        for name, raw in state.sources.items():
            parts = name.casefold().split("/")
            if not any("/".join(parts[:end]) in shadows for end in range(1, len(parts) + 1)):
                sources[name] = raw
        for name in sorted(staged):
            sources[name] = _bounded_project_bytes(root, name, project_view)
        verify()
    if len(sources) > _LIMITS.max_files or sum(map(len, sources.values())) > change_history.MAX_SOURCE_BYTES:
        raise W.Problem("atlas_capacity", "暂存版本的图谱源码超过读取容量", 413)
    return sources


def current_snapshot(auth, *, project_view=None):
    with _LOCK, _safe_errors():
        _recheck(auth)
        root = Path(auth["path"])
        protected = baseline.read_snapshot_guard()
        state, _, _ = _refresh(root, protected)
        snapshot = state.snapshot
        if project_view is not None:
            staged = _staged_sources(state, root, project_view, protected)
            if staged != state.sources:
                # A plan or check can see its own staged version. The persisted
                # workspace graph and user-facing view continue to use live files.
                parse_boundaries(staged.get(CONFIG_NAME), root=root)
                one_off = _engine(root, state.runtime)
                try:
                    snapshot, _ = _extract(one_off, staged)
                finally:
                    _close(one_off)
        _recheck(auth)
        return snapshot


def _git(root, args, input=None, accepted=(0,)):
    exe = W.git_exe()
    if not exe:
        raise W.Problem("atlas_git", "当前目录有 Git 记录，但宿主 Git 不可用", 503)
    env = {name: value for name, value in os.environ.items() if name.upper() not in _GIT_ROUTE}
    result = subprocess.run([exe, "--no-replace-objects", "--no-optional-locks", "-c", "core.longpaths=true",
                             "-c", "core.fsmonitor=false", "-C", str(root), *args],
                            input=input, capture_output=True, check=False, timeout=40,
                            env=env, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    if result.returncode not in accepted:
        raise W.Problem("atlas_git", "宿主 Git 无法读取当前代码目录的已留存版本", 409)
    return result.stdout


def _ignored(root, paths):
    if not paths:
        return set()
    request = b"".join(name.encode("utf-8") + b"\0" for name in sorted(paths))
    args = ["check-ignore", "--no-index", "-z", "--stdin"]
    if W.checkout_marker(root) is not None:
        output = _git(root, args, request, accepted=(0, 1))
    else:
        # Use the same Git ignore interpretation as the text index for folders
        # without a checkout marker. Only ancestors of the proposed paths matter.
        parents = {parent for name in paths for parent in Path(name).parents}
        if not any((root / parent / ".gitignore").is_file() for parent in parents):
            return set()
        with tempfile.TemporaryDirectory(prefix="modot-atlas-rules-") as metadata:
            _git(root, ["-c", "init.templateDir=", "init", "--quiet", "--bare", metadata])
            output = _git(root, ["--git-dir=" + metadata, "--work-tree=" + str(root), *args],
                          request, accepted=(0, 1))
    return {value.decode("utf-8") for value in output.split(b"\0") if value}


def _git_tree(root, revision, protected):
    objects, links, skipped, total = {}, set(), False, 0
    for entry in _git(root, ["ls-tree", "-rlz", revision, "--", "."]).split(b"\0"):
        if not entry:
            continue
        head, encoded = entry.split(b"\t", 1)
        mode, kind, object_id, size = head.split()
        path = encoded.decode("utf-8")
        if not _selected_path(root, path, protected):
            continue
        if mode == b"120000":
            if path == CONFIG_NAME:
                raise BoundaryError("Git 基线的 atlas.boundaries.json 是链接")
            links.add(path)
            continue
        if kind != b"blob" or mode not in {b"100644", b"100755"}:
            continue
        size = int(size)
        if size > _LIMITS.max_file_bytes:
            if path == CONFIG_NAME:
                raise BoundaryError("Git 基线的 atlas.boundaries.json 超过最大可读取大小")
            skipped = True
            continue
        if len(objects) == _LIMITS.max_files or total + size > change_history.MAX_SOURCE_BYTES:
            raise W.Problem("atlas_capacity", "Git 基线超过图谱源码容量，请选择更小的代码目录", 413)
        objects[path] = (object_id, size)
        total += size
    ignored = _ignored(root, objects.keys() - {CONFIG_NAME})
    return {path: meta for path, meta in objects.items() if path not in ignored}, links, skipped


def _git_contents(root, objects, current):
    sources, requested = {}, {}
    for path, (oid, size) in objects.items():
        if path in current:
            raw = current[path]
            if len(raw) == size:
                payload = b"blob " + str(size).encode("ascii") + b"\0" + raw
                digest = (sha1(payload) if len(oid) == 40 else sha256(payload)).hexdigest().encode("ascii")
                if digest == oid:
                    sources[path] = raw
                    continue
        requested[path] = (oid, size)
    if requested:
        output = _git(root, ["cat-file", "--batch"], b"".join(oid + b"\n" for oid, _ in requested.values()))
        stream = BytesIO(output)
        for path, (oid, size) in requested.items():
            if stream.readline() != oid + b" blob " + str(size).encode("ascii") + b"\n":
                raise BoundaryError("Git 源文件与基线对象不一致")
            raw = stream.read(size)
            if len(raw) != size or stream.read(1) != b"\n":
                raise BoundaryError("Git 基线文件未返回完整")
            sources[path] = raw
    return sources


def _initial_snapshot(root, state, protected):
    if state.initial is None:
        state.initial = Snapshot(**index.atlas_initial_snapshot(root, state.snapshot))
    base = state.initial
    selected = {path for path in base.files if _selected_path(root, path, protected)}
    selected -= _ignored(root, selected - {CONFIG_NAME})
    if len(selected) == len(base.files):
        return base
    files = {path: digest for path, digest in base.files.items() if path in selected}
    nodes = tuple(row for row in base.nodes if row["path"] in selected)
    identifiers = {row["id"] for row in nodes}
    edges = tuple(row for row in base.edges if row["path"] in selected
                  and row["source"] in identifiers and row["target"] in identifiers)
    unresolved = tuple(row for row in base.unresolved if row["path"] in selected)
    return replace(base, files=files, revision=change_history.version(files),
                   nodes=nodes, edges=edges, unresolved=unresolved)


def _workspace_pair(root, protected):
    state, skipped, missing_ts = _refresh(root, protected)
    marker = W.checkout_marker(root)
    revision = (_git(root, ["rev-parse", "--verify", "HEAD"], accepted=(0, 128)).decode("ascii").strip()
                if marker is not None else "")
    if not revision:
        initial = _initial_snapshot(root, state, protected)
        notice = "当前目录没有可用的 Git 提交。以首次打开图谱的源码快照为参照。"
        return initial, state.snapshot, {}, {}, "workspace-initial", notice, skipped, missing_ts
    if not re.fullmatch("[0-9a-f]{40}|[0-9a-f]{64}", revision):
        raise BoundaryError("Git 基线标识不可核对")
    objects, links, base_skipped = _git_tree(root, revision, protected)
    key = revision, objects, links
    if state.base_key != key:
        retained = _git_contents(root, objects, state.sources)
        parse_boundaries(retained.get(CONFIG_NAME), links=links)
        # Parse the historical tree with its own compiler session. Live edits
        # retain the compiler cache for their own source versions.
        one_off = _engine(root, state.runtime)
        try:
            state.base, base_ts = _extract(one_off, retained)
        finally:
            _close(one_off)
        state.base_key = key
        state.base_ts = base_ts
    return (state.base, state.snapshot, objects, {}, "workspace-git",
            "当前代码目录相对 Git HEAD 的结构变化，包含用户和 Agent 的修改。",
            skipped or base_skipped, missing_ts or state.base_ts)


def _retained_sources(file_versions):
    result, skipped, size = {}, False, 0
    for path, meta in sorted(file_versions.items()):
        if meta["kind"] == "absent":
            continue
        if meta["kind"] != "text" or meta.get("bytes", 0) > _LIMITS.max_file_bytes:
            if path == CONFIG_NAME:
                raise BoundaryError("保留的 atlas.boundaries.json 不可读取")
            skipped = True
            continue
        try:
            raw = change_history.raw_content(meta)
        except W.Problem:
            if path == CONFIG_NAME:
                raise
            skipped = True
            continue
        size += len(raw)
        if len(result) == _LIMITS.max_files or size > change_history.MAX_SOURCE_BYTES:
            raise W.Problem("atlas_capacity", "保留历史的图谱源码超过读取容量，请缩小范围", 413)
        result[path] = raw
    return result, skipped


def _retained_pair(auth, root, scope, run_id, protected):
    record = change_ranges.materialize(auth["conversationId"], auth["resourceId"], scope, run_id)
    if record["resourcePath"] != auth["path"]:
        raise W.Problem("workroom_changed", "保留的审查版本属于另一检出目录", 409)
    with change_history.database() as db:
        stored = change_history.load_snapshot(db, record["baseline"])
    before, after = dict(stored["files"]), dict(stored["files"])
    for row in record["files"]:
        path = row["path"]
        before[path], after[path] = row["before"], row["after"]
    approved = {path for path in before.keys() | after.keys() if _selected_path(root, path, protected)}
    approved -= _ignored(root, approved - {CONFIG_NAME})
    before = {path: meta for path, meta in before.items() if path in approved}
    after = {path: meta for path, meta in after.items() if path in approved}
    base_raw, base_skipped = _retained_sources(before)
    head_raw, head_skipped = _retained_sources(after)
    one_off = _engine(root, _host_runtime())
    try:
        base, base_ts = _extract(one_off, base_raw)
        head, head_ts = _extract(one_off, head_raw)
    finally:
        _close(one_off)
    coverage = "explicit-targets" if record.get("projectBaseline") == "unavailable" else "retained"
    versions = {path: [before.get(path), after.get(path)] for path in approved}
    # Keep the original file indices for the versioned review route. A hidden
    # path has an empty slot instead of moving every later file's index.
    paths = [row["path"] if row["path"] in approved else "" for row in record["files"]]
    return (base, head, versions, dict(id=record["id"], revision=record["revision"], paths=paths),
            coverage, record["notice"], base_skipped or head_skipped, base_ts or head_ts)


def _projection(auth, run_id, before, after, coverage):
    from . import atlas_observations
    return atlas_observations.project(auth, run_id, before, after, coverage=coverage)


def _remember(auth, result, versions, scope, before, after):
    token = result["revision"]
    key = auth["conversationId"], auth["resourceId"], auth["scopeRevision"], auth["path"], token
    frame = result["frames"][0]
    graph = frame["document"]["codeGraph"]
    symbols = {}
    for node in graph["nodes"]:
        snapshot = before if node["change"] == "removed" else after
        symbols[node["id"]] = node, snapshot.files[node["path"]]
    _VIEWS[key] = frame["id"], symbols, versions, scope
    _VIEWS.move_to_end(key)
    while len(_VIEWS) > _MAX_VIEWS:
        _VIEWS.popitem(last=False)


def view(conversation_id, resource_id, scope_revision, scope="workspace", run_id=None):
    if scope not in {"workspace", "task", "run"} or (scope == "run") != bool(run_id):
        raise W.Problem("atlas_scope", "选择工作区、任务历史或明确的一轮运行", 400)
    auth = authority(conversation_id, resource_id, scope_revision)
    root = Path(auth["path"])
    with _LOCK, _safe_errors():
        _recheck(auth)
        protected = baseline.read_snapshot_guard()
        if scope == "workspace":
            pair = _workspace_pair(root, protected)
        else:
            pair = _retained_pair(auth, root, scope, run_id, protected)
        before, after, versions, range_link, coverage, notice, skipped, missing_ts = pair
        if skipped:
            notice += " 部分源文件过大或保留版本缺失，未计入图谱。"
        if missing_ts:
            notice += " TypeScript 编译器不可用，未提取 TypeScript 和 JavaScript 的结构。"
        elif not skipped and not ((before.files.keys() | after.files.keys()) - {CONFIG_NAME}):
            notice += " 没有可分析的 Python、TypeScript 或 JavaScript 源码。"
        document = _projection(auth, run_id, before, after, coverage)
        label = {"workspace": "工作区", "run": "本次运行", "task": "任务累计"}[scope]
        frame = dict(id=scope, label=label, document=document)
        result = dict(frames=[frame], activeId=scope, coverage=coverage, notice=notice)
        if range_link:
            result["range"] = range_link
        result["revision"] = change_history.version(result)
        _recheck(auth)
        _remember(auth, result, versions, scope, before, after)
        return result


def source(conversation_id, resource_id, scope_revision, revision, frame_id, symbol_id):
    auth = authority(conversation_id, resource_id, scope_revision)
    root = Path(auth["path"])
    key = conversation_id, resource_id, scope_revision, str(root), revision
    with _LOCK, _safe_errors():
        _recheck(auth)
        observed = _VIEWS.get(key)
        if observed is None or observed[0] != frame_id:
            raise W.Problem("atlas_changed", "图谱版本已变化或过期，请刷新后定位源码", 409)
        _, symbols, versions, scope = observed
        if symbol_id not in symbols:
            raise W.Problem("atlas_symbol", "此符号不属于所选图谱版本", 404)
        node, fingerprint = symbols[symbol_id]
        path = node["path"]
        if (not _selected_path(root, path, baseline.read_snapshot_guard())
                or (path != CONFIG_NAME and path in _ignored(root, {path}))):
            raise W.Problem("resource_denied", "所选图谱源码不可读取", 403)
        removed = node["change"] == "removed"
        if scope == "workspace":
            if removed and path not in versions:
                raise W.Problem("atlas_source_unavailable", "首次快照未保留已移除源码", 404)
            raw = _git_contents(root, {path: versions[path]}, {})[path] if removed else _read_source(root, path)
        else:
            meta = versions.get(path, [None, None])[0 if removed else 1]
            raw = change_history.raw_content(meta) if meta else None
        if raw is None or sha256(raw).hexdigest() != fingerprint:
            raise W.Problem("atlas_changed", "源码已不属于所选图谱版本，请刷新后读取", 409)
        suffix = Path(path).suffix.casefold()
        text = _source_text(raw, suffix)
        line_breaks = r"\r\n?|\n" if suffix == ".py" else r"\r\n?|[\n\u2028\u2029]"
        lines = re.split(line_breaks, leaks.redact_source(text))
        first, last = node["startLine"], node["endLine"]
        _recheck(auth)
        return dict(path=path, startLine=first, endLine=last, text="\n".join(lines[first - 1:last]))


@contextmanager
def _safe_errors():
    try:
        yield
    except (BoundaryError, SyntaxError, UnicodeError, TypeScriptExtractionError) as error:
        raise W.Problem("atlas_source_invalid", "图谱源码、边界配置或编译器无法校验：" + str(error), 409) from error
    except (OSError, subprocess.SubprocessError) as error:
        raise W.Problem("atlas_source_unavailable", "图谱源文件或宿主索引当前不可读取", 409) from error
