"""Fingerprint-verified AI architectural abstractions stored outside the project."""

from __future__ import annotations

from collections import defaultdict
from hashlib import sha256
import json
from pathlib import Path
from tempfile import NamedTemporaryFile

from .boundaries import BoundaryError, is_link, project_path_parts, project_root
from .engine import cache_directory
from .shared_projects import read_lock, write_lock


_VERSION = 2
_MAX_NAME = 80
_MAX_SUMMARY = 180
_MAX_DETAIL = 400
_MAX_CAPABILITY = 48
_MAX_CAPABILITIES = 5


def module_fingerprint(paths, file_digests) -> str:
    """Legacy content hash of sorted live file digests belonging to one module or submodule."""
    rows = [[path, file_digests[path]] for path in sorted(paths) if path in file_digests]
    encoded = json.dumps(rows, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return sha256(encoded).hexdigest()


class StructuralIndex:
    """Pre-indexed O(1)-per-path structural view for module/submodule boundary fingerprinting."""

    def __init__(self, snapshot_or_nodes, edges=None):
        if hasattr(snapshot_or_nodes, "nodes"):
            nodes = snapshot_or_nodes.nodes
            edge_list = snapshot_or_nodes.edges if edges is None else edges
        else:
            nodes = snapshot_or_nodes
            edge_list = edges or ()
        self.exports_by_path: dict[str, list[list[str]]] = defaultdict(list)
        self.out_paths_by_path: dict[str, set[str]] = defaultdict(set)
        node_path: dict[str, str] = {}
        for node in nodes:
            if node.get("change") == "removed":
                continue
            path = node["path"]
            node_path[node["id"]] = path
            if node.get("exported") or node.get("entrypoint"):
                ep = node.get("entrypoint")
                ep_sig = f"{ep.get('kind')}:{ep.get('name')}" if isinstance(ep, dict) else ""
                self.exports_by_path[path].append([
                    node["id"],
                    str(node.get("kind") or ""),
                    str(node.get("signature") or ""),
                    ep_sig,
                ])
        for edge in edge_list:
            if edge.get("change") == "removed":
                continue
            sp = node_path.get(edge["source"])
            dp = node_path.get(edge["target"])
            if sp and dp and sp != dp:
                self.out_paths_by_path[sp].add(dp)

    def fingerprint(self, paths) -> str:
        live_paths = sorted(set(paths))
        path_set = set(live_paths)
        exports: list[list[str]] = []
        ext_deps: set[str] = set()
        for path in live_paths:
            if path in self.exports_by_path:
                exports.extend(self.exports_by_path[path])
            for dep in self.out_paths_by_path.get(path, ()):
                if dep not in path_set:
                    ext_deps.add(dep)
        exports.sort()
        payload = {"files": live_paths, "exports": exports, "deps": sorted(ext_deps)}
        encoded = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        return "struct:" + sha256(encoded).hexdigest()


def structural_fingerprint(paths, snapshot_or_nodes, edges=None) -> str:
    """Hash structural boundary of a module/submodule: files, exported APIs/entrypoints, and external deps."""
    return StructuralIndex(snapshot_or_nodes, edges).fingerprint(paths)


def symbol_fingerprint(node: dict, file_digests: dict[str, str] | None = None) -> str:
    """Per-symbol AST/body fingerprint so editing one function never stales untouched siblings."""
    raw = node.get("fingerprint")
    if isinstance(raw, str) and len(raw) == 64:
        return "sym:" + raw
    if file_digests and node.get("path") in file_digests:
        return file_digests[node["path"]]
    return sha256(str(node.get("id") or "").encode("utf-8")).hexdigest()


def symbol_fingerprints_map(snapshot) -> dict[str, str]:
    """Return {symbolId: per-symbol fingerprint} for all live symbols in a snapshot."""
    return {
        node["id"]: symbol_fingerprint(node, snapshot.files)
        for node in snapshot.nodes
        if node["path"] in snapshot.files
    }


def fingerprint_stale(saved_fp: str, current_fp: str, *, legacy_fp: str | None = None) -> bool:
    """Compare layered fingerprint while staying backward-compatible with untouched legacy hashes."""
    if saved_fp == current_fp:
        return False
    if legacy_fp is not None and not saved_fp.startswith(("struct:", "sym:")) and saved_fp == legacy_fp:
        return False
    return True


def relation_fingerprint(from_fp: str, to_fp: str) -> str:
    return sha256(f"{from_fp}\0{to_fp}".encode("utf-8")).hexdigest()


def relation_stale(
    saved_fp: str,
    src_fp: str | None,
    dst_fp: str | None,
    *,
    legacy_src_fp: str | None = None,
    legacy_dst_fp: str | None = None,
) -> bool:
    if not src_fp or not dst_fp:
        return False
    if saved_fp == relation_fingerprint(src_fp, dst_fp):
        return False
    if legacy_src_fp and legacy_dst_fp and saved_fp == relation_fingerprint(legacy_src_fp, legacy_dst_fp):
        return False
    return True


def _clean_text(value, limit: int, label: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{label} must be a non-empty string.")
    text = " ".join(value.split())
    return text if len(text) <= limit else text[:limit - 1].rstrip() + "…"


def _clean_capabilities(value, label: str) -> list[str]:
    if not isinstance(value, list):
        raise ValueError(f"{label} must be an array of short capability phrases.")
    out: list[str] = []
    seen: set[str] = set()
    for idx, item in enumerate(value[:_MAX_CAPABILITIES]):
        text = _clean_text(item, _MAX_CAPABILITY, f"{label}[{idx}]")
        if text not in seen:
            seen.add(text)
            out.append(text)
    return out


class AnnotationStore:
    """Persist verified 4D/3D/2D/relation notes per project with automatic staleness."""

    def __init__(self, root, cache_root):
        self.root = project_root(root)
        self.path = cache_directory(self.root, cache_root) / "annotations.json"

    @staticmethod
    def _empty() -> dict:
        return {"files": {}, "modules": {}, "submodules": {}, "relations": {}, "symbols": {}}

    def disk_signature(self) -> tuple[int, int] | None:
        """O(1) stat signature so readers detect cross-process background annotation writes."""
        try:
            info = self.path.lstat()
        except OSError:
            return None
        if is_link(info):
            return None
        return (int(info.st_mtime_ns), int(info.st_size))

    @staticmethod
    def count_entries(data: dict | None) -> int:
        if not isinstance(data, dict):
            return 0
        sub_count = sum(len(v) for v in (data.get("submodules") or {}).values() if isinstance(v, list))
        return (
            len(data.get("modules") or {})
            + sub_count
            + len(data.get("files") or {})
            + len(data.get("relations") or {})
            + len(data.get("symbols") or {})
        )

    def load(self) -> dict:
        if not self.path.exists() and not self.path.is_symlink():
            return self._empty()
        with read_lock(self.path.with_suffix(".lock")):
            return self._load_locked()

    def snapshot(self) -> tuple[dict, tuple[int, int] | None]:
        """Return notes and their generation together for a graph projection."""
        with write_lock(self.path.with_suffix(".lock")):
            return self._load_locked(), self.disk_signature()

    def _load_locked(self) -> dict:
        try:
            info = self.path.lstat()
        except FileNotFoundError:
            return self._empty()
        if is_link(info):
            raise BoundaryError("The Atlas annotation store cannot be a linked file.")
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return self._empty()
        if not isinstance(raw, dict) or raw.get("version") not in (1, _VERSION):
            return self._empty()
        files = raw.get("files") if isinstance(raw.get("files"), dict) else {}
        modules = raw.get("modules") if isinstance(raw.get("modules"), dict) else {}
        submodules = raw.get("submodules") if isinstance(raw.get("submodules"), dict) else {}
        relations = raw.get("relations") if isinstance(raw.get("relations"), dict) else {}
        symbols = raw.get("symbols") if isinstance(raw.get("symbols"), dict) else {}
        return {
            "files": {k: v for k, v in files.items() if _valid_record(k, v)},
            "modules": {k: v for k, v in modules.items() if _valid_record(k, v)},
            "submodules": {
                k: [item for item in v if _valid_submodule_record(item)]
                for k, v in submodules.items()
                if isinstance(k, str) and k and isinstance(v, list)
            },
            "relations": {k: v for k, v in relations.items() if _valid_record(k, v)},
            "symbols": {k: v for k, v in symbols.items() if _valid_record(k, v)},
        }

    def apply(
        self,
        updates,
        *,
        live_files: dict[str, str],
        live_modules: dict[str, list[str]],
        live_submodules: dict[str, list[str]] | None = None,
        live_symbols: dict[str, str] | None = None,
        structural_fp_fn=None,
        clear: bool = False,
        before_replace=None,
    ) -> dict:
        """Validate target existence against the live snapshot and persist atomically."""
        with write_lock(self.path.with_suffix(".lock")):
            return self._apply(
                updates, live_files=live_files, live_modules=live_modules,
                live_submodules=live_submodules, live_symbols=live_symbols,
                structural_fp_fn=structural_fp_fn, clear=clear, before_replace=before_replace,
            )

    def _apply(
        self, updates, *, live_files, live_modules, live_submodules,
        live_symbols, structural_fp_fn, clear, before_replace,
    ) -> dict:
        if not isinstance(updates, list):
            raise ValueError("annotations must be an array.")
        data = self._empty() if clear else self._load_locked()
        updated = 0
        removed = 0
        sub_map = live_submodules or {}
        sym_map = live_symbols
        mod_fp_fn = structural_fp_fn or (lambda paths: module_fingerprint(paths, live_files))

        def endpoint_fp(endpoint: str) -> str | None:
            if endpoint in live_modules:
                return mod_fp_fn(live_modules[endpoint])
            if endpoint in sub_map:
                return mod_fp_fn(sub_map[endpoint])
            if endpoint in live_files:
                return live_files[endpoint]
            if sym_map is not None and endpoint in sym_map:
                return sym_map[endpoint]
            if sym_map is None and "#" in endpoint:
                file_part = endpoint.split("#", 1)[0]
                if file_part in live_files:
                    return live_files[file_part]
            return None

        for idx, item in enumerate(updates):
            if not isinstance(item, dict):
                raise ValueError(f"annotations[{idx}] must be an object.")
            kind = item.get("targetType")
            if kind not in {"file", "module", "relation", "submodule", "symbol"}:
                raise ValueError(
                    f"annotations[{idx}].targetType must be 'file', 'module', 'relation', 'submodule', or 'symbol'."
                )
            target = item.get("target")
            if not isinstance(target, str) or not target.strip():
                raise ValueError(f"annotations[{idx}].target must be a non-empty string.")
            target = target.strip()

            if kind == "submodule":
                if target not in live_modules:
                    raise ValueError(f"annotations[{idx}] targets unknown 4D module: {target!r}")
                groups = item.get("submodules")
                if groups is None or (isinstance(groups, list) and not groups):
                    if target in data["submodules"]:
                        del data["submodules"][target]
                        removed += 1
                    continue
                if not isinstance(groups, list):
                    raise ValueError(f"annotations[{idx}].submodules must be an array.")
                allowed = set(live_modules[target])
                assigned: set[str] = set()
                cleaned_groups = []
                for g_idx, group in enumerate(groups):
                    if not isinstance(group, dict):
                        raise ValueError(f"annotations[{idx}].submodules[{g_idx}] must be an object.")
                    g_name = _clean_text(group.get("name"), _MAX_NAME, f"annotations[{idx}].submodules[{g_idx}].name")
                    g_paths = group.get("paths")
                    if not isinstance(g_paths, list) or not g_paths:
                        raise ValueError(f"annotations[{idx}].submodules[{g_idx}].paths must be a non-empty array.")
                    valid_paths = []
                    for path in g_paths:
                        if not isinstance(path, str) or path not in allowed:
                            raise ValueError(
                                f"annotations[{idx}].submodules[{g_idx}] path {path!r} is not in module {target!r}."
                            )
                        if path in assigned:
                            raise ValueError(
                                f"annotations[{idx}].submodules[{g_idx}] duplicates path {path!r}."
                            )
                        assigned.add(path)
                        valid_paths.append(path)
                    valid_paths.sort()
                    rec = {
                        "id": _clean_text(
                            group.get("id") or f"{target}::ai-{g_idx + 1}", 96,
                            f"annotations[{idx}].submodules[{g_idx}].id",
                        ),
                        "name": g_name,
                        "paths": valid_paths,
                        "fingerprint": mod_fp_fn(valid_paths),
                        "isHub": bool(group.get("isHub", False)),
                        "isTest": bool(group.get("isTest", False)),
                    }
                    if group.get("summary") is not None and str(group["summary"]).strip():
                        rec["summary"] = _clean_text(
                            group["summary"], _MAX_SUMMARY, f"annotations[{idx}].submodules[{g_idx}].summary",
                        )
                    cleaned_groups.append(rec)
                    sub_map[rec["id"]] = valid_paths
                data["submodules"][target] = cleaned_groups
                updated += 1
                continue

            bucket = (
                data["files"] if kind == "file"
                else data["modules"] if kind == "module"
                else data["symbols"] if kind == "symbol"
                else data["relations"]
            )
            summary = item.get("summary")
            if summary is None or (isinstance(summary, str) and not summary.strip()):
                if target in bucket:
                    del bucket[target]
                    removed += 1
                continue

            if kind == "file":
                project_path_parts(target)
                if target not in live_files:
                    raise ValueError(f"annotations[{idx}] targets unknown file outside snapshot: {target!r}")
                fingerprint = live_files[target]
            elif kind == "module":
                if target not in live_modules:
                    raise ValueError(f"annotations[{idx}] targets unknown module: {target!r}")
                fingerprint = mod_fp_fn(live_modules[target])
            elif kind == "symbol":
                if "#" not in target:
                    raise ValueError(f"annotations[{idx}] symbol target must be '<path>#<symbol>': {target!r}")
                file_part = target.split("#", 1)[0]
                project_path_parts(file_part)
                if sym_map is not None:
                    if target not in sym_map:
                        raise ValueError(f"annotations[{idx}] targets unknown symbol outside snapshot: {target!r}")
                    fingerprint = sym_map[target]
                else:
                    if file_part not in live_files:
                        raise ValueError(f"annotations[{idx}] targets symbol in unknown file: {target!r}")
                    fingerprint = live_files[file_part]
            else:
                if "->" not in target:
                    raise ValueError(f"annotations[{idx}] relation target must be '<from>-><to>': {target!r}")
                src_ep, dst_ep = (part.strip() for part in target.split("->", 1))
                src_fp, dst_fp = endpoint_fp(src_ep), endpoint_fp(dst_ep)
                if not src_fp or not dst_fp:
                    raise ValueError(f"annotations[{idx}] relation targets unknown endpoints: {target!r}")
                target = f"{src_ep}->{dst_ep}"
                fingerprint = relation_fingerprint(src_fp, dst_fp)

            record = {
                "summary": _clean_text(summary, _MAX_SUMMARY, f"annotations[{idx}].summary"),
                "fingerprint": fingerprint,
            }
            if kind == "module":
                if item.get("name") is not None and str(item["name"]).strip():
                    record["name"] = _clean_text(item["name"], _MAX_NAME, f"annotations[{idx}].name")
                if item.get("capabilities") is not None:
                    caps = _clean_capabilities(item["capabilities"], f"annotations[{idx}].capabilities")
                    if caps:
                        record["capabilities"] = caps
            if item.get("detail") is not None:
                if isinstance(item["detail"], str) and item["detail"].strip():
                    record["detail"] = _clean_text(item["detail"], _MAX_DETAIL, f"annotations[{idx}].detail")
            bucket[target] = record
            updated += 1

        self._save(data, before_replace=before_replace)
        return {
            "updated": updated,
            "removed": removed,
            "fileAnnotations": len(data["files"]),
            "moduleAnnotations": len(data["modules"]),
            "submoduleGroups": len(data["submodules"]),
            "relationAnnotations": len(data["relations"]),
            "symbolAnnotations": len(data["symbols"]),
        }

    def _save(self, data: dict, *, before_replace=None):
        try:
            info = self.path.lstat()
        except FileNotFoundError:
            pass
        else:
            if is_link(info):
                raise BoundaryError("The Atlas annotation store cannot be a linked file.")
        payload = {
            "version": _VERSION,
            "files": data["files"],
            "modules": data["modules"],
            "submodules": data["submodules"],
            "relations": data["relations"],
            "symbols": data["symbols"],
        }
        temporary = None
        try:
            with NamedTemporaryFile(mode="w", dir=self.path.parent, encoding="utf-8", delete=False) as handle:
                temporary = Path(handle.name)
                json.dump(payload, handle, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
            if before_replace is not None:
                before_replace()
            temporary.replace(self.path)
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)


def _valid_fingerprint(fp) -> bool:
    if not isinstance(fp, str):
        return False
    if len(fp) == 64:
        return True
    if fp.startswith(("struct:", "sym:")):
        return len(fp.split(":", 1)[1]) == 64
    return False


def _valid_record(key, value) -> bool:
    return (
        isinstance(key, str) and bool(key)
        and isinstance(value, dict)
        and isinstance(value.get("summary"), str) and bool(value["summary"].strip())
        and _valid_fingerprint(value.get("fingerprint"))
    )


def _valid_submodule_record(value) -> bool:
    return (
        isinstance(value, dict)
        and isinstance(value.get("id"), str) and bool(value["id"])
        and isinstance(value.get("name"), str) and bool(value["name"].strip())
        and isinstance(value.get("paths"), list) and bool(value["paths"])
        and all(isinstance(p, str) and p for p in value["paths"])
        and _valid_fingerprint(value.get("fingerprint"))
    )
