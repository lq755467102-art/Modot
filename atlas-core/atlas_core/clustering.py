"""Deterministic 4D module discovery and modularity-bounded pure-code 3D submodule clustering."""

from __future__ import annotations

from collections import Counter, defaultdict
from hashlib import sha256
import math
from pathlib import Path
import re

from .boundaries import module_for


TEST_PATH_RE = re.compile(
    r"(?:^|/)(?:tests?|__tests__|specs?|bench|benchmarks|fixtures?)/"
    r"|(?:^|/)(?:test_|accept_|smoke_|_t_|_e2e_)"
    r"|(?:_test|_spec|_smoke|-smoke|\.test|\.spec|_electron)\.[a-z0-9]+$",
    re.IGNORECASE,
)
_WRAPPER_DIRS = frozenset({"src", "app", "lib", "packages", "pkg", "source"})
_PERIPHERAL_DIR_NAMES = frozenset({
    "tests", "test", "__tests__", "specs", "spec", "bench", "benchmarks",
    "demo", "demos", "examples", "example", "runs", "fixtures", "scratch", "tmp", "temp",
})
_GENERIC_TOKENS = frozenset({
    "index", "main", "app", "base", "core", "common", "shared", "helper", "helpers",
    "util", "utils", "type", "types", "const", "constants", "config", "init",
    "test", "tests", "spec", "specs", "mock", "mocks", "fixture", "fixtures",
    "smoke", "accept", "run", "mod", "module", "lib", "src", "v1", "v2", "v3",
    "e2e", "mk", "fake", "electron", "cjs", "mjs", "use",
})
_TEST_PREFIX_TOKENS = frozenset({"test", "accept", "smoke", "spec", "e2e", "t", "mk", "fake"})
_CAMEL_RE = re.compile(r"[A-Z]?[a-z]+|[A-Z]+(?=[A-Z][a-z]|\d|\b)|\d+")


def is_test_path(path: str) -> bool:
    return bool(TEST_PATH_RE.search(path))


def is_peripheral_group(module_id: str, paths: list[str]) -> bool:
    if module_id.startswith(".") or module_id.casefold() in _PERIPHERAL_DIR_NAMES:
        return True
    if not paths:
        return False
    test_ratio = sum(1 for p in paths if is_test_path(p)) / len(paths)
    return test_ratio >= 0.6


_KNOWN_SLUGS = {
    "共享底座": "hub",
    "测试与校验": "tests",
    "独立模块": "misc",
    "其他/独立文件": "misc",
    "顶层入口/共享": "entry",
    "顶层主干/入口": "entry",
    "其他子目录": "more",
}


def _slug(value: str) -> str:
    raw = value.strip()
    if raw in _KNOWN_SLUGS:
        return _KNOWN_SLUGS[raw]
    cleaned = re.sub(r"[^a-zA-Z0-9_-]+", "-", raw).strip("-_")
    if cleaned:
        return cleaned
    return "grp-" + sha256(raw.encode("utf-8")).hexdigest()[:6]


def _stem_tokens(path: str, *, strip_test_prefix: bool = False) -> list[str]:
    stem = Path(path).stem
    if stem == "__init__":
        parent = Path(path).parent.name
        stem = parent if parent else "init"
    raw_parts = re.split(r"[_\-.]+", stem)
    tokens: list[str] = []
    for part in raw_parts:
        if not part:
            continue
        sub = _CAMEL_RE.findall(part) or [part]
        for piece in sub:
            low = piece.lower()
            if strip_test_prefix and not tokens and low in _TEST_PREFIX_TOKENS:
                continue
            if len(low) >= 2:
                tokens.append(low)
    while strip_test_prefix and tokens and tokens[0] in _TEST_PREFIX_TOKENS:
        tokens = tokens[1:]
    return [tok for tok in tokens if tok not in _GENERIC_TOKENS and not tok.isdigit()]


def discover_4d_modules(
    live_paths: list[str],
    rules: dict,
) -> tuple[str, list[tuple[str, str, list[str]]]]:
    """Partition live code files into bounded 4D modules (auto-flattening tiny repos)."""
    if not live_paths:
        return "2d", []

    declared = rules.get("modules") or {}
    if declared:
        buckets: dict[str, list[str]] = defaultdict(list)
        for path in live_paths:
            owner = module_for(rules, path)
            if owner:
                buckets[owner].append(path)
            else:
                top = path.split("/")[0] if "/" in path else "root"
                buckets[top].append(path)
        items = sorted(
            ((mid, mid, sorted(paths)) for mid, paths in buckets.items()),
            key=lambda row: (-len(row[2]), row[0]),
        )
        mode = "2d" if len(live_paths) <= 8 and len(items) <= 1 else "4d"
        return mode, items

    top_dirs = {path.split("/")[0] if "/" in path else "root" for path in live_paths}
    if len(live_paths) <= 8 and len(top_dirs) <= 2:
        return "2d", [("root", "核心代码", live_paths)]

    raw_groups: dict[str, list[str]] = defaultdict(list)
    for path in live_paths:
        top = path.split("/")[0] if "/" in path else "root"
        raw_groups[top].append(path)

    # Promote one level if almost all code sits inside a single generic wrapper dir like src/.
    non_root = {k: v for k, v in raw_groups.items() if k != "root"}
    if len(non_root) == 1:
        wrapper, items = next(iter(non_root.items()))
        if wrapper.lower() in _WRAPPER_DIRS and len(items) > 8:
            sub_dirs: dict[str, list[str]] = defaultdict(list)
            for path in items:
                parts = path.split("/")
                sub_key = f"{wrapper}/{parts[1]}" if len(parts) > 2 else wrapper
                sub_dirs[sub_key].append(path)
            if len(sub_dirs) >= 2:
                raw_groups.pop(wrapper)
                for sk, spaths in sub_dirs.items():
                    raw_groups[sk].extend(spaths)

    ordered = sorted(
        ((mid, "根目录" if mid == "root" else mid, sorted(set(paths))) for mid, paths in raw_groups.items()),
        key=lambda row: (-len(row[2]), row[0]),
    )
    prod_groups = [row for row in ordered if not is_peripheral_group(row[0], row[2])]
    periph_groups = [row for row in ordered if is_peripheral_group(row[0], row[2])]

    if len(prod_groups) > 12:
        keep_prod = prod_groups[:11]
        rest_prod = sorted({path for _, _, paths in prod_groups[11:] for path in paths})
        keep_prod.append(("other", "其他板块", rest_prod))
        prod_groups = keep_prod

    if len(periph_groups) > 8:
        keep_periph = periph_groups[:7]
        rest_periph = sorted({path for _, _, paths in periph_groups[7:] for path in paths})
        keep_periph.append(("other-tests", "其他测试与脚本", rest_periph))
        periph_groups = keep_periph

    ordered = prod_groups + periph_groups

    has_3d = any(len(paths) > 7 for _, _, paths in ordered)
    return ("4d" if has_3d or len(ordered) >= 2 else "2d"), ordered


def _common_dir_prefix(paths: list[str]) -> list[str]:
    if not paths:
        return []
    dirs = [Path(p).parent.as_posix().split("/") if Path(p).parent.as_posix() != "." else [] for p in paths]
    prefix = dirs[0]
    for item in dirs[1:]:
        limit = min(len(prefix), len(item))
        shared = 0
        while shared < limit and prefix[shared] == item[shared]:
            shared += 1
        prefix = prefix[:shared]
    return prefix


def _relative_subdir(path: str, prefix_len: int) -> str:
    parts = path.split("/")
    rem = parts[prefix_len:]
    return rem[0] if len(rem) > 1 else "."


def _build_affinity(
    pool: list[str],
    pair_edges: dict[tuple[str, str], dict],
    *,
    strip_test_prefix: bool,
) -> tuple[dict[tuple[str, str], float], dict[str, list[str]], dict[str, set[str]]]:
    pool_set = set(pool)
    neighbors: dict[str, set[str]] = defaultdict(set)
    weights: dict[tuple[str, str], float] = defaultdict(float)

    for (u, v), rec in pair_edges.items():
        if u not in pool_set or v not in pool_set or u == v:
            continue
        neighbors[u].add(v)
        neighbors[v].add(u)
        a, b = (u, v) if u < v else (v, u)
        calls = rec.get("calls", 0)
        imports = rec.get("imports", 0)
        if calls > 0:
            weights[(a, b)] += 3.0 + min(3, calls - 1) * 0.75
        if imports > 0:
            weights[(a, b)] += 1.5

    tokens_by_path: dict[str, list[str]] = {
        p: _stem_tokens(p, strip_test_prefix=strip_test_prefix) for p in pool
    }
    token_df: Counter[str] = Counter()
    primary_df: Counter[str] = Counter()
    for toks in tokens_by_path.values():
        for t in set(toks):
            token_df[t] += 1
        if toks:
            primary_df[toks[0]] += 1

    # Ignore tokens appearing in >25% of files (IDF filter prevents mega-gluing).
    max_df = max(2, int(len(pool) * 0.25))
    by_primary: dict[str, list[str]] = defaultdict(list)
    by_token: dict[str, list[str]] = defaultdict(list)
    for p in pool:
        toks = tokens_by_path[p]
        if toks and 2 <= primary_df[toks[0]] <= max_df:
            by_primary[toks[0]].append(p)
        for t in set(toks[1:]):
            if 2 <= token_df[t] <= max_df:
                by_token[t].append(p)

    # Scale clique edges by 1 / sqrt(group_size) so large prefix cliques don't distort modularity volume.
    for group in by_primary.values():
        scale = 2.6 / math.sqrt(max(2, len(group) - 1))
        for i in range(len(group)):
            for j in range(i + 1, len(group)):
                a, b = (group[i], group[j]) if group[i] < group[j] else (group[j], group[i])
                weights[(a, b)] += scale

    for group in by_token.values():
        scale = 1.2 / math.sqrt(max(2, len(group) - 1))
        for i in range(len(group)):
            for j in range(i + 1, len(group)):
                a, b = (group[i], group[j]) if group[i] < group[j] else (group[j], group[i])
                weights[(a, b)] += scale

    # Second-order shared neighbor Jaccard (only when sharing >=2 neighbors and moderate fan-out).
    co_counts: Counter[tuple[str, str]] = Counter()
    for _, nbrs in neighbors.items():
        if len(nbrs) < 2 or len(nbrs) > 22:
            continue
        ordered = sorted(nbrs)
        for i in range(len(ordered)):
            for j in range(i + 1, len(ordered)):
                co_counts[(ordered[i], ordered[j])] += 1
    for (a, b), shared in co_counts.items():
        if shared < 2:
            continue
        union = len(neighbors[a] | neighbors[b])
        if union > 0:
            weights[(a, b)] += 1.2 * (shared / union)

    return weights, tokens_by_path, neighbors


def _separate_hubs(pool: list[str], pair_edges: dict[tuple[str, str], dict]) -> tuple[list[str], list[str]]:
    if len(pool) < 10:
        return [], list(pool)
    pool_set = set(pool)
    in_deg: Counter[str] = Counter()
    out_deg: Counter[str] = Counter()
    for (u, v) in pair_edges:
        if u in pool_set and v in pool_set and u != v:
            out_deg[u] += 1
            in_deg[v] += 1

    min_in = max(3, int(len(pool) * 0.14))
    very_high_in = max(5, int(len(pool) * 0.25))
    candidates = [
        p for p in pool
        if (in_deg[p] >= min_in and in_deg[p] >= max(1, out_deg[p]) * 1.6)
        or in_deg[p] >= very_high_in
    ]
    candidates.sort(key=lambda p: (-in_deg[p], out_deg[p], p))
    hub_cap = max(3, min(12, len(pool) // 6))
    hubs = sorted(candidates[:hub_cap])
    hub_set = set(hubs)
    rest = [p for p in pool if p not in hub_set]
    if len(rest) < 4:
        return [], list(pool)
    return hubs, rest


def _cluster_name(
    paths: list[str],
    tokens_by_path: dict[str, list[str]],
    neighbors: dict[str, set[str]],
    prefix_len: int,
) -> str:
    subdir_counts = Counter(_relative_subdir(p, prefix_len) for p in paths)
    named_subdirs = [(d, c) for d, c in subdir_counts.most_common() if d != "." and d.lower() not in _WRAPPER_DIRS]
    if len(subdir_counts) == 1 and named_subdirs:
        return named_subdirs[0][0]
    if named_subdirs and named_subdirs[0][1] >= max(2, math.ceil(len(paths) * 0.65)):
        return named_subdirs[0][0]

    primary = Counter(tokens_by_path[p][0] for p in paths if tokens_by_path.get(p))
    all_toks = Counter(t for p in paths for t in set(tokens_by_path.get(p, ())))
    prim_common = [(tok, cnt) for tok, cnt in primary.most_common(4) if cnt >= 2]
    if prim_common:
        top_tok, top_cnt = prim_common[0]
        if len(prim_common) == 1 or top_cnt >= max(3, math.ceil(len(paths) * 0.55)) or top_cnt >= prim_common[1][1] * 2:
            return top_tok
        return f"{top_tok} · {prim_common[1][0]}"
    any_common = [(tok, cnt) for tok, cnt in all_toks.most_common(4) if cnt >= 2]
    if any_common:
        top_tok, top_cnt = any_common[0]
        if len(any_common) == 1 or top_cnt >= max(3, math.ceil(len(paths) * 0.55)) or top_cnt >= any_common[1][1] * 2:
            return top_tok
        return f"{top_tok} · {any_common[1][0]}"

    ranked = sorted(
        paths,
        key=lambda p: (1 if Path(p).stem in {"__init__", "index"} else 0, -len(neighbors.get(p, ())), p),
    )
    stem = Path(ranked[0]).stem
    return Path(ranked[0]).parent.name if stem in {"__init__", "index"} and Path(ranked[0]).parent.name else stem


def _agglomerate(
    pool: list[str],
    pair_edges: dict[tuple[str, str], dict],
    *,
    prefix_len: int,
    strip_test_prefix: bool,
    target_max: int,
) -> list[tuple[str, list[str]]]:
    """Modularity-guided (Delta-Q) bounded clustering that prevents snowball mega-clusters."""
    if not pool:
        return []
    weights, tokens_by_path, neighbors = _build_affinity(
        pool, pair_edges, strip_test_prefix=strip_test_prefix,
    )
    if len(pool) <= 3:
        return [(_cluster_name(pool, tokens_by_path, neighbors, prefix_len), sorted(pool))]

    if len(pool) <= 14:
        target = min(3, target_max)
    elif len(pool) <= 32:
        target = min(4, target_max)
    elif len(pool) <= 75:
        target = min(5, target_max)
    else:
        target = min(6, target_max)
    target = max(2, target)

    # Seed tight primary-stem families up to micro_cap so huge flat dirs stay fast and lexically crisp.
    micro_cap = max(8, math.ceil(len(pool) / target))
    hard_cap = max(10, int(math.ceil(len(pool) * 0.34)))

    clusters: list[list[str]] = []
    used: set[str] = set()
    primary_buckets: dict[str, list[str]] = defaultdict(list)
    for p in pool:
        toks = tokens_by_path.get(p, ())
        if toks:
            primary_buckets[toks[0]].append(p)
    for _, members in sorted(primary_buckets.items()):
        if 2 <= len(members) <= min(18, micro_cap):
            clusters.append(sorted(members))
            used.update(members)
    for p in pool:
        if p not in used:
            clusters.append([p])

    # Compute node degrees and total graph weight m for Newman-Girvan modularity gain.
    deg: dict[str, float] = defaultdict(float)
    total_m = 0.0
    for (u, v), w in weights.items():
        if w > 0.0:
            deg[u] += w
            deg[v] += w
            total_m += w

    cluster_vol: dict[int, float] = {i: sum(deg.get(p, 0.0) for p in members) for i, members in enumerate(clusters)}
    pair_w: dict[tuple[int, int], float] = {}
    active = set(range(len(clusters)))
    if total_m > 0.0:
        # Map each file to its initial cluster id for O(E) pair_w construction.
        owner = {p: i for i, members in enumerate(clusters) for p in members}
        for (u, v), w in weights.items():
            ci, cj = owner[u], owner[v]
            if ci == cj or w <= 0.0:
                continue
            key = (ci, cj) if ci < cj else (cj, ci)
            pair_w[key] = pair_w.get(key, 0.0) + w

    def merge_pair(i: int, j: int):
        clusters[i] = sorted(clusters[i] + clusters[j])
        cluster_vol[i] = cluster_vol[i] + cluster_vol[j]
        active.remove(j)
        pair_w.pop((i, j), None)
        for k in list(active):
            if k == i:
                continue
            kj = (k, j) if k < j else (j, k)
            ki = (k, i) if k < i else (i, k)
            moved = pair_w.pop(kj, 0.0)
            if moved > 0.0:
                pair_w[ki] = pair_w.get(ki, 0.0) + moved

    # Phase A: Greedy modularity gain (gamma=1.25) with strict hard_cap prevents snowballing!
    gamma = 1.25
    two_m2 = 2.0 * total_m * total_m if total_m > 0.0 else 1.0
    while len(active) > target and total_m > 0.0 and pair_w:
        best_key = None
        best_dq = 0.0
        for (i, j), w in pair_w.items():
            if i not in active or j not in active or w <= 0.0:
                continue
            if len(clusters[i]) + len(clusters[j]) > hard_cap:
                continue
            dq = (w / total_m) - gamma * ((cluster_vol[i] * cluster_vol[j]) / two_m2)
            if dq > best_dq or (
                dq == best_dq and best_key is not None and dq > 0.0
                and (clusters[i][0], clusters[j][0]) < (clusters[best_key[0]][0], clusters[best_key[1]][0])
            ):
                best_dq = dq
                best_key = (i, j)
        if best_key is None or best_dq <= 0.0:
            break
        merge_pair(best_key[0], best_key[1])

    # Phase B: Balanced consolidation of connected micro-clusters until <= target (still respecting hard_cap).
    while len(active) > target and pair_w:
        best_key = None
        best_score = 0.0
        for (i, j), w in pair_w.items():
            if i not in active or j not in active or w <= 0.0:
                continue
            combined = len(clusters[i]) + len(clusters[j])
            if combined > hard_cap:
                continue
            score = w / math.sqrt(len(clusters[i]) * len(clusters[j]))
            # Prefer merging smaller clusters first to keep sizes balanced.
            score /= (1.0 + 0.05 * combined)
            if score > best_score or (
                score == best_score and best_key is not None and score > 0.0
                and (clusters[i][0], clusters[j][0]) < (clusters[best_key[0]][0], clusters[best_key[1]][0])
            ):
                best_score = score
                best_key = (i, j)
        if best_key is None or best_score <= 0.0:
            break
        merge_pair(best_key[0], best_key[1])

    # Keep top `target` cohesive clusters; fold remaining tiny/unconnected tail into an expandable bucket.
    final_ids = sorted(active, key=lambda idx: (-len(clusters[idx]), clusters[idx][0]))
    primary_ids = final_ids[:target]
    overflow_ids = final_ids[target:]
    misc_paths: list[str] = []

    for idx in overflow_ids:
        best_target = None
        best_w = 0.0
        for pid in primary_ids:
            if len(clusters[pid]) + len(clusters[idx]) > hard_cap:
                continue
            key = (pid, idx) if pid < idx else (idx, pid)
            w = pair_w.get(key, 0.0)
            if w > best_w:
                best_w = w
                best_target = pid
        if best_target is not None and best_w > 0.0:
            clusters[best_target] = sorted(clusters[best_target] + clusters[idx])
        else:
            misc_paths.extend(clusters[idx])

    result: list[tuple[str, list[str]]] = []
    min_primary_size = 3 if len(pool) >= 40 else 2
    for pid in sorted(primary_ids, key=lambda idx: (-len(clusters[idx]), clusters[idx][0])):
        members = clusters[pid]
        if len(members) < min_primary_size and len(primary_ids) > 2:
            misc_paths.extend(members)
        else:
            result.append((_cluster_name(members, tokens_by_path, neighbors, prefix_len), members))
    if misc_paths:
        result.append(("独立模块", sorted(misc_paths)))
    return result


def discover_3d_submodules(
    module_id: str,
    paths: list[str],
    pair_edges: dict[tuple[str, str], dict],
    *,
    ai_submodules: list[dict] | None = None,
) -> list[dict]:
    """Build bounded 3D submodules (3..6 business groups + optional hub/test buckets)."""
    live_set = set(paths)
    if not paths:
        return []

    # Honor AI semantic 3D grouping if supplied and valid for this module.
    if ai_submodules:
        assigned: set[str] = set()
        out: list[dict] = []
        for idx, item in enumerate(ai_submodules):
            valid_paths = sorted(p for p in item.get("paths", ()) if p in live_set and p not in assigned)
            if not valid_paths:
                continue
            assigned.update(valid_paths)
            sid = item.get("id") or f"{module_id}::ai-{idx + 1}"
            out.append({
                "id": sid,
                "moduleId": module_id,
                "name": item["name"],
                "summary": item.get("summary", ""),
                "annotationSource": "ai",
                "stale": bool(item.get("stale", False)),
                "isHub": bool(item.get("isHub", False)),
                "isTest": bool(item.get("isTest", False)),
                "paths": valid_paths,
                "newPaths": [],
            })
        if out:
            leftover = sorted(live_set - assigned)
            if leftover:
                weights, _, _ = _build_affinity(paths, pair_edges, strip_test_prefix=False)
                for p in leftover:
                    best_sub = None
                    best_w = 0.0
                    for sub in out:
                        if sub["isHub"] or sub["isTest"]:
                            continue
                        w = sum(weights.get((p, q) if p < q else (q, p), 0.0) for q in sub["paths"])
                        if w > best_w:
                            best_w = w
                            best_sub = sub
                    if best_sub is not None and best_w > 0.0:
                        best_sub["paths"] = sorted(best_sub["paths"] + [p])
                        best_sub["newPaths"].append(p)
                    else:
                        extra = next((s for s in out if s["id"] == f"{module_id}::new"), None)
                        if extra is None:
                            extra = {
                                "id": f"{module_id}::new",
                                "moduleId": module_id,
                                "name": "新增未归组",
                                "summary": "",
                                "annotationSource": "facts",
                                "stale": False,
                                "isHub": False,
                                "isTest": False,
                                "paths": [],
                                "newPaths": [],
                            }
                            out.append(extra)
                        extra["paths"] = sorted(extra["paths"] + [p])
                        extra["newPaths"].append(p)
            return out

    # Skip artificial 3D layer for small modules (<=7 files drill directly to 2D files).
    if len(paths) <= 7:
        return []

    prefix_len = len(_common_dir_prefix(paths))
    test_ratio = sum(1 for p in paths if is_test_path(p)) / len(paths)
    is_test_module = test_ratio >= 0.65

    test_files: list[str] = []
    work_pool: list[str] = []
    if not is_test_module:
        for p in paths:
            (test_files if is_test_path(p) else work_pool).append(p)
    else:
        work_pool = list(paths)

    if len(work_pool) <= 6 and not test_files:
        return []

    sub_buckets: dict[str, list[str]] = defaultdict(list)
    for p in work_pool:
        sub_buckets[_relative_subdir(p, prefix_len)].append(p)
    named_subs = {k: sorted(v) for k, v in sub_buckets.items() if k != "."}
    root_files = sorted(sub_buckets.get(".", ()))

    groups: list[dict] = []
    used_ids: set[str] = set()

    def make_id(label: str) -> str:
        base = f"{module_id}::{_slug(label)}"
        cand = base
        n = 2
        while cand in used_ids:
            cand = f"{base}-{n}"
            n += 1
        used_ids.add(cand)
        return cand

    def add_group(name: str, members: list[str], *, is_hub: bool = False, is_test: bool = False):
        if not members:
            return
        groups.append({
            "id": make_id(name),
            "moduleId": module_id,
            "name": name,
            "summary": "",
            "annotationSource": "facts",
            "stale": False,
            "isHub": is_hub,
            "isTest": is_test,
            "paths": sorted(members),
            "newPaths": [],
        })

    ordered_subs = sorted(named_subs.items(), key=lambda kv: (-len(kv[1]), kv[0]))

    # Case 1: Clean real subdirectories (well-balanced, no single giant subdir).
    if (
        len(ordered_subs) >= 2
        and len(ordered_subs[0][1]) <= max(20, int(len(work_pool) * 0.70))
        and len(root_files) <= int(len(work_pool) * 0.55)
    ):
        for name, members in ordered_subs[:6]:
            add_group(name, members)
        if root_files:
            add_group("顶层入口/共享", root_files, is_hub=len(root_files) <= 6)
        overflow = [p for _, members in ordered_subs[6:] for p in members]
        if overflow:
            add_group("其他子目录", overflow)
    # Case 2: One dominant subdir (e.g., desktop/renderer-v2) alongside real sibling dirs / root files.
    elif ordered_subs and len(ordered_subs[0][1]) >= 14 and (len(ordered_subs) >= 2 or len(root_files) >= 3):
        dom_name, dom_paths = ordered_subs[0]
        sibling_groups = [(name, members) for name, members in ordered_subs[1:3] if len(members) >= 2]
        minor_siblings = [p for name, members in ordered_subs[1:] if (name, members) not in sibling_groups for p in members]
        other_root = sorted(root_files + minor_siblings)
        budget = max(3, 6 - len(sibling_groups) - (1 if other_root else 0))
        dom_prefix = len(_common_dir_prefix(dom_paths))
        hubs, business = _separate_hubs(dom_paths, pair_edges)
        sibling_names = {sname for sname, _ in sibling_groups}
        for cname, members in _agglomerate(
            business, pair_edges, prefix_len=dom_prefix, strip_test_prefix=is_test_module, target_max=budget,
        ):
            if cname in {"独立模块", "其他/独立文件"}:
                label = f"{dom_name} 通用"
            elif cname in sibling_names:
                label = f"{dom_name}/{cname}"
            else:
                label = cname
            add_group(label, members)
        for sname, smembers in sibling_groups:
            add_group(sname, smembers)
        if other_root:
            add_group("顶层主干/入口", other_root)
        if hubs:
            add_group("共享底座", hubs, is_hub=True)
    # Case 3: Flat directory pool -> Hub separation + Modularity bounded clustering.
    else:
        hubs, business = _separate_hubs(work_pool, pair_edges)
        for cname, members in _agglomerate(
            business, pair_edges, prefix_len=prefix_len, strip_test_prefix=is_test_module, target_max=6,
        ):
            add_group(cname, members)
        if hubs:
            add_group("共享底座", hubs, is_hub=True)

    if test_files:
        add_group("测试与校验", test_files, is_test=True)

    # Don't create a pointless 1-group 3D layer; drill directly to 2D files instead.
    if len(groups) <= 1:
        return []
    return groups
