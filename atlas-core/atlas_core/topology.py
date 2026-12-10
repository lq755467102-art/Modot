"""Deterministic neutral-layer topology clustering, logic-flow tracing, and AI overlay verification."""

from __future__ import annotations

from collections import Counter, defaultdict
import math
from pathlib import Path
import re


_CODE_SUFFIXES = frozenset({".py", ".ts", ".tsx", ".js", ".jsx", ".mts", ".cts", ".mjs", ".cjs"})
_CALL_KINDS = frozenset({"call", "jsx", "route", "tool"})
_TEST_PATH_RE = re.compile(
    r"(?:^|/)(?:tests?|__tests__|specs?|bench|benchmarks|fixtures?)/"
    r"|(?:^|/)(?:test_|accept_|smoke_)"
    r"|(?:_test|_spec|_smoke|-smoke|\.test|\.spec|_electron)\.[a-z0-9]+$",
    re.IGNORECASE,
)
_UI_PATH_RE = re.compile(
    r"\.(?:tsx|jsx)$|(?:^|/)(?:ui|web|frontend|client|desktop|renderer|views?|pages?|components?)/",
    re.IGNORECASE,
)
_ENTRY_STEM_RE = re.compile(
    r"^(?:main|app|index|cli|server|bridge|router|routes|api|gateway|entry|entrypoint|controller|handler|__main__)$",
    re.IGNORECASE,
)
_DATA_STEM_RE = re.compile(
    r"(?:store|storage|db|database|repo|repository|cache|state|session|memory|index|schema|model|catalog|data|loader|dataset)",
    re.IGNORECASE,
)
_STOP_TOKENS = frozenset({
    "test", "tests", "spec", "util", "utils", "helper", "helpers", "common", "base",
    "core", "index", "main", "init", "types", "type", "config", "data", "service",
    "manager", "client", "server", "use", "src", "lib", "app", "mod", "module",
    "v1", "v2", "v3", "cjs", "mjs", "py", "ts", "tsx", "js", "jsx",
})
_EFFECT_LABELS = {
    "file_read": "读文件",
    "file_write": "写文件",
    "network": "网络调用",
    "process": "子进程执行",
    "credential_read": "读取凭据",
    "database_read": "读数据库",
    "database_write": "写数据库",
}
_ENTRY_LABELS = {
    "http": "HTTP 接口",
    "cli": "CLI 入口",
    "export": "对外导出",
    "ui": "界面组件",
    "mcp": "MCP 工具",
    "task_core": "核心任务入口",
}
_STATUS_LABELS = {
    "planned": "拟定计划",
    "verified": "实测通过",
    "failed": "实测失败",
    "stale": "源码已变待复验",
}


def _tokens(path: str) -> list[str]:
    stem = Path(path).stem
    # Split snake_case, kebab-case, and camelCase cleanly.
    spaced = re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", stem)
    raw = [part.lower() for part in re.split(r"[^A-Za-z0-9]+", spaced) if part]
    return [tok for tok in raw if len(tok) >= 2]


def _meaningful_tokens(path: str) -> list[str]:
    toks = [tok for tok in _tokens(path) if tok not in _STOP_TOKENS]
    return toks if toks else _tokens(path)


def _change_aggregate(changes) -> str:
    unique = {item for item in changes if item}
    if not unique:
        return "unchanged"
    if len(unique) == 1:
        return next(iter(unique))
    if unique == {"added", "unchanged"} or "added" in unique and unique <= {"added", "unchanged"}:
        return "added"
    return "modified"


def _is_test_path(path: str) -> bool:
    return bool(_TEST_PATH_RE.search(path))


def _code_scope(paths: list[str]) -> str:
    if not paths:
        return "."
    dirs = Counter(str(Path(p).parent).replace("\\", "/") for p in paths)
    top_dir, top_count = dirs.most_common(1)[0]
    if len(paths) <= 3:
        return " · ".join(Path(p).name for p in paths[:3])
    if top_dir == ".":
        return " · ".join(Path(p).name for p in paths[:2]) + f" (+{len(paths) - 2})"
    if top_count == len(paths):
        stems = [Path(p).name for p in paths[:2]]
        return f"{top_dir}/" if len(paths) > 4 else f"{top_dir}/ ({' · '.join(stems)})"
    return f"{top_dir}/ (+{len(paths) - top_count} 其他)"


def _cluster_flat_group(
    paths: list[str],
    undirected_edges: dict[str, dict[str, int]],
    in_degrees: dict[str, int],
    *,
    max_clusters: int = 6,
    min_cluster_size: int = 3,
) -> list[tuple[str, list[str]]]:
    """Deterministically partition a large flat directory via stem + edge cohesion."""
    ordered = sorted(paths)
    path_set = set(ordered)
    if len(ordered) <= max(min_cluster_size * 2, 8):
        return [(Path(ordered[0]).parent.name or "core", ordered)]

    # Build IDF/hub-dampened cohesion adjacency inside this group so ubiquitous
    # utilities (e.g. workbench.py imported by 70% of loop/) do not collapse
    # distinct feature families into one giant blob.
    neighbors: dict[str, dict[str, float]] = {p: {} for p in ordered}
    by_first: dict[str, list[str]] = defaultdict(list)
    by_token: dict[str, list[str]] = defaultdict(list)
    internal_deg: Counter[str] = Counter()

    for p in ordered:
        toks = _meaningful_tokens(p)
        if toks:
            by_first[toks[0]].append(p)
        for tok in dict.fromkeys(toks[:3]):
            by_token[tok].append(p)
        for dst in undirected_edges.get(p, ()):
            if dst in path_set and dst != p:
                internal_deg[p] += 1

    hub_cutoff = max(10, int(len(ordered) * 0.22))

    # 1. Static call/import edges inside this group (IDF-normalized against hubs).
    for src in ordered:
        deg_s = max(1, internal_deg[src])
        for dst, weight in undirected_edges.get(src, {}).items():
            if dst in path_set and dst != src:
                deg_d = max(1, internal_deg[dst])
                denom = math.sqrt(deg_s * deg_d)
                if deg_s >= hub_cutoff or deg_d >= hub_cutoff:
                    scaled = min(2.0, (weight * 2.0) / denom)
                else:
                    scaled = min(14.0, (weight * 8.0) / denom)
                neighbors[src][dst] = neighbors[src].get(dst, 0.0) + scaled

    # 2. Shared primary stem token (e.g. session*, provider*, memory*, atlas*).
    for tok, group in by_first.items():
        if 2 <= len(group) <= 40:
            bonus = 5.0 / math.sqrt(max(1.0, len(group) / 3.0))
            for i, a in enumerate(group):
                for b in group[i + 1:]:
                    neighbors[a][b] = neighbors[a].get(b, 0.0) + bonus
                    neighbors[b][a] = neighbors[b].get(a, 0.0) + bonus

    # 3. Secondary shared token (soft cohesion).
    for tok, group in by_token.items():
        if 2 <= len(group) <= 24:
            bonus = 1.6 / math.sqrt(max(1.0, len(group) / 3.0))
            for i, a in enumerate(group):
                for b in group[i + 1:]:
                    neighbors[a][b] = neighbors[a].get(b, 0.0) + bonus
                    neighbors[b][a] = neighbors[b].get(a, 0.0) + bonus

    # Deterministic synchronous-order label propagation (6 passes).
    labels = {p: (by_first_tok[0] if (by_first_tok := _meaningful_tokens(p)) else p) for p in ordered}
    for _ in range(6):
        changed = False
        for p in ordered:
            adj = neighbors[p]
            if not adj:
                continue
            scores: dict[str, float] = defaultdict(float)
            scores[labels[p]] += 3.0  # small inertia
            for other, w in adj.items():
                scores[labels[other]] += w
            best = min(scores.items(), key=lambda kv: (-round(kv[1], 6), kv[0]))[0]
            if best != labels[p]:
                labels[p] = best
                changed = True
        if not changed:
            break

    buckets: dict[str, list[str]] = defaultdict(list)
    for p in ordered:
        buckets[labels[p]].append(p)

    # Consolidate tiny/excess clusters into strongest-connected larger clusters.
    def cluster_edge_affinity(members: list[str], target_members: set[str]) -> float:
        total = 0.0
        for p in members:
            for other, w in neighbors[p].items():
                if other in target_members:
                    total += w
        return total

    sorted_clusters = sorted(buckets.items(), key=lambda kv: (-len(kv[1]), kv[0]))
    kept = sorted_clusters[:max_clusters]
    overflow = sorted_clusters[max_clusters:]

    # Also fold singletons/tiny clusters if we have enough clusters.
    if len(kept) > 2:
        stable = [(cid, list(items)) for cid, items in kept if len(items) >= min_cluster_size]
        tiny = [(cid, list(items)) for cid, items in kept if len(items) < min_cluster_size]
        if stable:
            kept = stable
            overflow = tiny + overflow

    kept_sets = [set(items) for _, items in kept]
    for _, items in overflow:
        best_idx = 0
        best_score = -1
        for idx, kset in enumerate(kept_sets):
            score = cluster_edge_affinity(items, kset)
            if score > best_score:
                best_score = score
                best_idx = idx
        kept[best_idx][1].extend(items)
        kept_sets[best_idx].update(items)

    # Generate crisp, honest labels from each cluster's top hub file + shared stem.
    named: list[tuple[str, list[str]]] = []
    used_names: Counter[str] = Counter()
    for cid, items in kept:
        members = sorted(items)
        tok_counts = Counter(tok for p in members for tok in set(_meaningful_tokens(p)[:2]))
        hub = min(members, key=lambda p: (-in_degrees.get(p, 0), len(Path(p).stem), p))
        hub_stem = Path(hub).stem
        top_tok = min(tok_counts, key=lambda tok: (-tok_counts[tok], tok), default=hub_stem)
        label = top_tok if tok_counts[top_tok] >= max(2, len(members) // 3) else hub_stem
        used_names[label] += 1
        final_label = label if used_names[label] == 1 else f"{label}-{used_names[label]}"
        named.append((final_label, members))
    return sorted(named, key=lambda item: (-len(item[1]), item[0]))


def _summarize_file(
    path: str,
    symbols: list[dict],
    bindings_by_target: dict[str, dict],
    in_count: int,
    out_count: int,
) -> tuple[str, str, str]:
    """Return (role, detail, provenance) for one source file using bindings or real static facts."""
    # Prefer an explicit AI binding targeting this file or one of its primary symbols.
    file_binding = bindings_by_target.get(path) or bindings_by_target.get(f"{path}#<module>")
    if file_binding:
        return file_binding["meaning"], file_binding["plannedLink"], "ai_report"
    for sym in symbols:
        sym_binding = bindings_by_target.get(sym["id"])
        if sym_binding:
            return sym_binding["meaning"], sym_binding["plannedLink"], "ai_report"

    # Pure deterministic summary from AST exports, entrypoints, and effects.
    callables = [s for s in symbols if s["kind"] in {"function", "class", "component", "method"} and not s["name"].startswith("_")]
    exported = [s for s in callables if s.get("exported")]
    chosen = exported or callables
    entries = [s["entrypoint"] for s in symbols if "entrypoint" in s]
    effects = sorted({eff for s in symbols for eff in s.get("effects", ())})

    parts = []
    if entries:
        entry_desc = _ENTRY_LABELS.get(entries[0]["kind"], entries[0]["kind"])
        parts.append(f"{entry_desc}（{entries[0]['name']}）")
    elif _is_test_path(path):
        parts.append("自动化测试与回归验证")

    if chosen:
        top_names = "、".join(s["name"] for s in chosen[:3])
        if len(chosen) > 3:
            parts.append(f"提供 {top_names} 等 {len(chosen)} 项核心能力")
        else:
            parts.append(f"提供 {top_names}")
    elif not parts:
        parts.append("模块定义与配置支撑")

    if effects:
        eff_text = " / ".join(_EFFECT_LABELS.get(e, e) for e in effects[:3])
        parts.append(f"涉及 {eff_text}")

    role = "；".join(parts[:2])
    detail_bits = [f"共 {len(symbols)} 个静态符号", f"上游被 {in_count} 个文件调用", f"下游调用 {out_count} 个文件"]
    if effects:
        detail_bits.append("副作用：" + "、".join(_EFFECT_LABELS.get(e, e) for e in effects))
    return role, "，".join(detail_bits) + "。", "structure"


def _domain_role(name: str, paths: list[str], file_roles: dict[str, str], in_w: int, out_w: int, is_test: bool) -> str:
    if is_test:
        return f"包含 {len(paths)} 个验证/测试文件，独立守护主代码不回归"
    if len(paths) == 1:
        return file_roles.get(paths[0], f"{name} 模块")
    hub_names = "、".join(Path(p).stem for p in paths[:3])
    if in_w == 0 and out_w > 0:
        return f"入口与调用板块（{hub_names} 等 {len(paths)} 文件），承接外部请求并驱动下游"
    if in_w > 0 and out_w > 0:
        if in_w >= out_w * 1.5:
            return f"高复用核心板块（{hub_names} 等 {len(paths)} 文件），支撑多方上游调用"
        return f"核心业务与编排板块（{hub_names} 等 {len(paths)} 文件），承上启下串联核心逻辑"
    if in_w > 0:
        return f"基础支撑板块（{hub_names} 等 {len(paths)} 文件），供多方上游模块复用"
    return f"聚合 {hub_names} 等 {len(paths)} 个协同文件"


def _auto_logic_flows(
    mode: str,
    live_paths: list[str],
    path_to_domain: dict[str, str],
    domain_names: dict[str, str],
    symbols_by_path: dict[str, list[dict]],
    sym_by_id: dict[str, dict],
    call_edges: list[dict],
    file_roles: dict[str, str],
    steps: list[dict],
    alerts: list[dict],
) -> list[dict]:
    """Synthesize real deterministic causal walkthroughs (from recorded steps + entrypoint call chains)."""
    flows: list[dict] = []
    alerts_by_path: dict[str, list[dict]] = defaultdict(list)
    for alert in alerts:
        for anchor in alert.get("anchors", ()):
            alerts_by_path[anchor["path"]].append(alert)

    # 1. If the run has recorded behaviorPlane steps, turn them into a verified causal flow first!
    if steps:
        flow_steps = []
        prev_key = None
        for idx, step in enumerate(steps[:8], start=1):
            anchor = step["codeAnchors"][0]
            path = anchor["path"]
            dom_id = path_to_domain.get(path)
            sym = sym_by_id.get(anchor["symbolId"])
            status = step["status"]
            branches = [{
                "cond": f"当前校验状态：{_STATUS_LABELS.get(status, status)}",
                "outcome": (
                    f"已关联实测回执 {step['receipt']['evidenceRef']}（{'通过' if step['receipt']['outcome'] == 'passed' else '失败'}）"
                    if "receipt" in step else "尚无实测回执，待运行验收确认"
                ),
                "tone": "success" if status == "verified" else ("warning" if status in {"failed", "stale"} else "primary"),
            }]
            step_obj = {
                "num": idx,
                "title": step["title"],
                "path": path,
                "symbolId": anchor["symbolId"],
                "input": f"位置 {step['location']} 触发" if idx == 1 else "承接上一步骤执行结果",
                "action": file_roles.get(path, f"执行 {sym['name'] if sym else Path(path).name}"),
                "output": f"产出验证锚点 {Path(path).name}:{anchor['startLine']}",
                "branches": branches,
            }
            if mode == "layered" and dom_id:
                step_obj["domainId"] = dom_id
            cur_key = dom_id if (mode == "layered" and dom_id) else path
            if prev_key and prev_key != cur_key:
                step_obj["edgeFrom"] = prev_key
                step_obj["edgeLabel"] = f"步骤 {idx - 1}→{idx}"
            prev_key = cur_key
            flow_steps.append(step_obj)
        flows.append({
            "id": "flow:recorded-steps",
            "name": "本轮登记业务链路",
            "trigger": f"共 {len(steps)} 个已登记业务步骤（自动绑定实测回执）",
            "provenance": "ai_report",
            "stale": any(s["status"] == "stale" for s in steps),
            "steps": flow_steps,
        })

    # 2. Trace up to 2 real deterministic call chains across files from top entrypoints / hubs!
    outgoing_by_sym: dict[str, list[dict]] = defaultdict(list)
    incoming_count: Counter[str] = Counter()
    for edge in call_edges:
        if edge["change"] == "removed":
            continue
        if edge["source"] == edge["target"]:
            continue
        src = sym_by_id.get(edge["source"])
        dst = sym_by_id.get(edge["target"])
        if not src or not dst or src["path"] == dst["path"]:
            continue
        if _is_test_path(src["path"]) or _is_test_path(dst["path"]):
            continue
        outgoing_by_sym[edge["source"]].append(edge)
        incoming_count[edge["target"]] += 1

    # Score candidate roots: entrypoints or changed/orchestrator functions with cross-file outgoing calls.
    candidates = []
    for sym_id, out_list in outgoing_by_sym.items():
        sym = sym_by_id[sym_id]
        if sym["kind"] not in {"function", "method", "component", "class"}:
            continue
        score = len({sym_by_id[e["target"]]["path"] for e in out_list}) * 3
        if "entrypoint" in sym:
            score += 12
        if sym.get("change") in {"added", "modified"}:
            score += 8
        if _ENTRY_STEM_RE.match(Path(sym["path"]).stem):
            score += 6
        if incoming_count[sym_id] == 0:
            score += 4
        candidates.append((-score, sym["path"], sym["startLine"], sym_id))
    candidates.sort()

    used_root_paths: set[str] = set()
    for _, root_path, _, root_sym_id in candidates:
        if len(flows) >= (3 if steps else 2):
            break
        if root_path in used_root_paths:
            continue

        # Walk greedily up to 4 distinct files along real static call edges.
        chain_syms = [sym_by_id[root_sym_id]]
        visited_paths = {root_path}
        cur_id = root_sym_id
        for _ in range(3):
            next_edges = [
                e for e in outgoing_by_sym.get(cur_id, ())
                if sym_by_id[e["target"]]["path"] not in visited_paths
            ]
            if not next_edges:
                break
            # Prefer moving to a function that itself continues the chain (or is in a different domain).
            next_edge = min(
                next_edges,
                key=lambda e: (
                    0 if path_to_domain.get(sym_by_id[e["target"]]["path"]) != path_to_domain.get(sym_by_id[cur_id]["path"]) else 1,
                    -len(outgoing_by_sym.get(e["target"], ())),
                    sym_by_id[e["target"]]["path"],
                    sym_by_id[e["target"]]["startLine"],
                ),
            )
            nxt = sym_by_id[next_edge["target"]]
            chain_syms.append(nxt)
            visited_paths.add(nxt["path"])
            cur_id = nxt["id"]

        if len(chain_syms) < 2:
            continue
        used_root_paths.add(root_path)

        flow_steps = []
        prev_key = None
        for idx, sym in enumerate(chain_syms, start=1):
            path = sym["path"]
            dom_id = path_to_domain.get(path)
            effects = sym.get("effects", ())
            branches = []
            for alert in alerts_by_path.get(path, ())[:2]:
                branches.append({
                    "cond": f"体检提醒（{alert['code']}）",
                    "outcome": alert["message"],
                    "tone": "warning",
                })
            if effects:
                eff_names = "、".join(_EFFECT_LABELS.get(e, e) for e in effects[:3])
                branches.append({
                    "cond": f"涉及外部副作用（{eff_names}）",
                    "outcome": "需留意输入边界、失败重试或权限约束",
                    "tone": "warning" if any(e in {"file_write", "process", "credential_read", "database_write"} for e in effects) else "primary",
                })
            if idx == len(chain_syms) and not branches:
                branches.append({
                    "cond": "链路抵达终端执行节点",
                    "outcome": f"在 {Path(path).name} 完成状态更新或结果返回",
                    "tone": "success",
                })

            nxt_sym = chain_syms[idx] if idx < len(chain_syms) else None
            prev_sym = chain_syms[idx - 2] if idx > 1 else None
            step_obj = {
                "num": idx,
                "title": f"{sym['name']}() · {Path(path).name}",
                "path": path,
                "symbolId": sym["id"],
                "input": (
                    f"外部触发 {sym['entrypoint']['name']}"
                    if idx == 1 and "entrypoint" in sym
                    else (f"由 {Path(prev_sym['path']).name}::{prev_sym['name']}() 传入调用" if prev_sym else f"入口启动 {Path(path).name}")
                ),
                "action": file_roles.get(path, f"执行 {sym.get('signature') or sym['name']}"),
                "output": (
                    f"向下游调用 {Path(nxt_sym['path']).name}::{nxt_sym['name']}()"
                    if nxt_sym else "返回执行结果并结束当前调用链"
                ),
                "branches": branches,
            }
            if mode == "layered" and dom_id:
                step_obj["domainId"] = dom_id
            cur_key = dom_id if (mode == "layered" and dom_id) else path
            if prev_key and prev_key != cur_key:
                step_obj["edgeFrom"] = prev_key
                step_obj["edgeLabel"] = f"调用 {sym['name']}"
            prev_key = cur_key
            flow_steps.append(step_obj)

        root_sym = chain_syms[0]
        dom_label = domain_names.get(path_to_domain.get(root_path, ""), Path(root_path).stem)
        flows.append({
            "id": f"flow:auto:{len(flows) + 1}:{Path(root_path).stem}",
            "name": f"{root_sym['name']} 主链路",
            "trigger": f"从 {dom_label}（{Path(root_path).name}::{root_sym['name']}）发起",
            "provenance": "structure",
            "stale": False,
            "steps": flow_steps,
        })

    return flows


def build_architecture(delta: dict, after_files: dict[str, str], ai_overlay: dict | None = None) -> dict:
    """Build deterministic neutral-layer architecture + auto logic flows, optionally merging verified AI overlay."""
    graph = delta["codeGraph"]
    nodes = graph["nodes"]
    edges = graph["edges"]
    raw_files = graph.get("files", [])
    plane = delta["behaviorPlane"]
    alerts = delta.get("consistencyAlerts", [])

    file_change: dict[str, str] = {}
    file_fp: dict[str, str] = dict(after_files)
    for row in raw_files:
        file_change[row["path"]] = row["change"]
        if row["change"] != "removed":
            file_fp.setdefault(row["path"], row["fingerprint"])

    symbols_by_path: dict[str, list[dict]] = defaultdict(list)
    sym_by_id: dict[str, dict] = {}
    for sym in nodes:
        sym_by_id[sym["id"]] = sym
        if sym.get("change") != "removed":
            symbols_by_path[sym["path"]].append(sym)

    live_code_paths = sorted(
        p for p in (set(symbols_by_path.keys()) | set(file_fp.keys()))
        if file_change.get(p) != "removed" and (p in symbols_by_path or Path(p).suffix.casefold() in _CODE_SUFFIXES)
    )

    if not live_code_paths:
        return {
            "mode": "flat",
            "provenance": "structure",
            "stale": False,
            "summary": "当前范围暂无可静态解析的代码文件。",
            "driftAlerts": [],
            "layers": [],
            "domains": [],
            "submodules": [],
            "relations": [],
            "fileSummaries": [],
            "flows": [],
        }

    # Build file-level directed & undirected weighted dependency graphs.
    file_edges: dict[tuple[str, str], dict] = {}
    undirected: dict[str, dict[str, int]] = defaultdict(lambda: defaultdict(int))
    file_in_deg: Counter[str] = Counter()
    file_out_deg: Counter[str] = Counter()
    live_set = set(live_code_paths)

    for edge in edges:
        if edge.get("change") == "removed":
            continue
        src = sym_by_id.get(edge["source"])
        dst = sym_by_id.get(edge["target"])
        if not src or not dst:
            continue
        sp, dp = src["path"], dst["path"]
        if sp == dp or sp not in live_set or dp not in live_set:
            continue
        w = 3 if edge["kind"] in _CALL_KINDS else 1
        rec = file_edges.get((sp, dp))
        if rec is None:
            rec = {"weight": 0, "calls": 0, "imports": 0, "changes": set()}
            file_edges[(sp, dp)] = rec
        rec["weight"] += w
        if edge["kind"] in _CALL_KINDS:
            rec["calls"] += 1
        else:
            rec["imports"] += 1
        rec["changes"].add(edge.get("change", "unchanged"))
        undirected[sp][dp] += w
        undirected[dp][sp] += w

    for (sp, dp) in file_edges:
        file_out_deg[sp] += 1
        file_in_deg[dp] += 1

    bindings_by_target = {b["target"]: b for b in plane.get("bindings", ())}
    file_meta: dict[str, tuple[str, str, str]] = {}
    for p in live_code_paths:
        file_meta[p] = _summarize_file(p, symbols_by_path.get(p, []), bindings_by_target, file_in_deg[p], file_out_deg[p])
    file_roles = {p: meta[0] for p, meta in file_meta.items()}

    # If a valid AI-authored architecture overlay is provided, project & host-verify it!
    refinements = (ai_overlay or {}).get("refinements") or ()
    if ai_overlay and ai_overlay.get("architecture"):
        merged = _apply_ai_architecture(
            ai_overlay["architecture"],
            ai_overlay.get("flows", ()),
            live_code_paths,
            file_fp,
            file_change,
            file_edges,
            file_meta,
            symbols_by_path,
            sym_by_id,
            edges,
            plane.get("steps", ()),
            alerts,
        )
        if merged is not None:
            if refinements:
                merged = _apply_refinements(
                    merged, refinements, live_set, file_fp, file_change, file_edges, undirected, file_in_deg, file_meta,
                )
            return merged

    # -------------------------------------------------------------------------
    # Deterministic Adaptive Topology (Zero Hardcoded Frontend/Backend/QA!)
    # -------------------------------------------------------------------------
    # 1. Tiny / single-core repos collapse automatically to flat 1-layer view.
    top_dirs = {p.split("/")[0] if "/" in p else "." for p in live_code_paths}
    if len(live_code_paths) <= 8 and len(top_dirs) <= 2:
        dom_id = "domain:core"
        sub_id = "sub:core"
        path_to_domain = {p: dom_id for p in live_code_paths}
        domain_names = {dom_id: "核心程序"}
        file_summaries = [
            {
                "path": p,
                "domainId": dom_id,
                "submoduleId": sub_id,
                "role": file_meta[p][0],
                "detail": file_meta[p][1],
                "change": file_change.get(p, "unchanged"),
                "provenance": file_meta[p][2],
                "stale": False,
            }
            for p in live_code_paths
        ]
        flows = _auto_logic_flows(
            "flat", live_code_paths, path_to_domain, domain_names,
            symbols_by_path, sym_by_id, edges, file_roles, plane.get("steps", ()), alerts,
        )
        if ai_overlay and ai_overlay.get("flows"):
            flows = _verify_ai_flows(ai_overlay["flows"], "flat", live_set, file_fp, path_to_domain, sym_by_id, edges) + flows
        return {
            "mode": "flat",
            "provenance": "structure",
            "stale": False,
            "summary": f"精简项目（{len(live_code_paths)} 个源码文件）：自动省略冗余层级，直接平铺零件连线。",
            "driftAlerts": [],
            "layers": [],
            "domains": [{
                "id": dom_id,
                "layerId": "layer:flat",
                "name": "核心程序",
                "codeScope": _code_scope(live_code_paths),
                "role": f"共 {len(live_code_paths)} 个直接协同的代码文件",
                "change": _change_aggregate(file_change.get(p, "unchanged") for p in live_code_paths),
                "fileCount": len(live_code_paths),
                "paths": live_code_paths,
                "submodules": [sub_id],
            }],
            "submodules": [{
                "id": sub_id,
                "domainId": dom_id,
                "name": "全部零件",
                "role": "单层直连视图",
                "change": _change_aggregate(file_change.get(p, "unchanged") for p in live_code_paths),
                "fileCount": len(live_code_paths),
                "paths": live_code_paths,
            }],
            "relations": [],
            "fileSummaries": file_summaries,
            "flows": flows,
        }

    # 2. Discover natural domains from directories + community-splitting mega-folders.
    raw_groups: dict[str, list[str]] = defaultdict(list)
    for p in live_code_paths:
        top = p.split("/")[0] if "/" in p else "root"
        raw_groups[top].append(p)

    discovered: list[tuple[str, str, list[str]]] = []  # (id, display_name, paths)
    for top, items in sorted(raw_groups.items()):
        items = sorted(items)
        is_test_bucket = sum(1 for p in items if _is_test_path(p)) >= max(1, int(len(items) * 0.65))
        if len(items) > 24 and not is_test_bucket:
            # Check if depth-2 subdirectories already split cleanly.
            sub_dirs: dict[str, list[str]] = defaultdict(list)
            for p in items:
                parts = p.split("/")
                sub_key = parts[1] if len(parts) > 2 else "."
                sub_dirs[sub_key].append(p)
            if len(sub_dirs) >= 2 and max(len(v) for v in sub_dirs.values()) <= len(items) * 0.8:
                for sub_key, sub_items in sorted(sub_dirs.items()):
                    if len(sub_items) >= 3 or len(sub_dirs) <= 4:
                        label = top if sub_key == "." else f"{top}/{sub_key}"
                        discovered.append((f"domain:{label}", label, sorted(sub_items)))
                    else:
                        discovered.append((f"domain:{top}", top, sorted(sub_items)))
            else:
                # Giant flat folder (e.g. loop/ with 240 files) -> deterministic cohesion clustering!
                for cluster_name, cluster_paths in _cluster_flat_group(items, undirected, file_in_deg, max_clusters=6):
                    did = f"domain:{top}:{cluster_name}"
                    display = f"{top} · {cluster_name}"
                    discovered.append((did, display, cluster_paths))
        else:
            discovered.append((f"domain:{top}", top, items))

    # Merge same domain IDs if any small depth-2 remainder collided, and cap total domains at 12.
    merged_domains: dict[str, tuple[str, list[str]]] = {}
    for did, name, items in discovered:
        if did in merged_domains:
            merged_domains[did][1].extend(items)
        else:
            merged_domains[did] = (name, list(items))

    domain_items = sorted(
        [(did, name, sorted(set(items))) for did, (name, items) in merged_domains.items()],
        key=lambda x: (-len(x[2]), x[0]),
    )
    if len(domain_items) > 12:
        keep = domain_items[:11]
        rest_paths = sorted({p for _, _, items in domain_items[11:] for p in items})
        keep.append(("domain:other", "其他支撑模块", rest_paths))
        domain_items = keep

    path_to_domain: dict[str, str] = {}
    for did, _, items in domain_items:
        for p in items:
            path_to_domain[p] = did

    # 3. Compute inter-domain directed edge weights from REAL static edges.
    dom_edges: dict[tuple[str, str], dict] = {}
    dom_in: Counter[str] = Counter()
    dom_out: Counter[str] = Counter()
    dom_internal: Counter[str] = Counter()
    for (sp, dp), rec in file_edges.items():
        sd, dd = path_to_domain.get(sp), path_to_domain.get(dp)
        if not sd or not dd:
            continue
        if sd == dd:
            dom_internal[sd] += rec["weight"]
            continue
        entry = dom_edges.get((sd, dd))
        if entry is None:
            entry = {"weight": 0, "calls": 0, "imports": 0, "changes": set()}
            dom_edges[(sd, dd)] = entry
        entry["weight"] += rec["weight"]
        entry["calls"] += rec["calls"]
        entry["imports"] += rec["imports"]
        entry["changes"].update(rec["changes"])

    # 4. Objective role classification into 1..4 neutral layers (OMIT empty layers!).
    is_test_dom: dict[str, bool] = {}
    domain_items_map = {d: it for d, _, it in domain_items}
    all_test_dom = {d: bool(it) and all(_is_test_path(p) for p in it) for d, it in domain_items_map.items()}
    for did, _, items in domain_items:
        test_ratio = sum(1 for p in items if _is_test_path(p)) / max(1, len(items))
        non_test_callers = sum(
            rec["weight"] for (sd, dd), rec in dom_edges.items()
            if dd == did and not all_test_dom.get(sd, False)
        )
        is_test_dom[did] = test_ratio >= 0.6 and non_test_callers == 0

    for (sd, dd), rec in dom_edges.items():
        if is_test_dom.get(sd):
            continue
        dom_out[sd] += rec["weight"]
        dom_in[dd] += rec["weight"]

    prod_domains = [item for item in domain_items if not is_test_dom[item[0]]]
    test_domains = [item for item in domain_items if is_test_dom[item[0]]]

    entry_ids: set[str] = set()
    core_ids: set[str] = set()
    ext_ids: set[str] = set()

    if len(prod_domains) <= 2:
        core_ids = {d[0] for d in prod_domains}
    else:
        # Identify entry/interface domains (high out/in ratio + UI/HTTP/CLI entry signals).
        for did, _, items in prod_domains:
            in_w, out_w = dom_in[did], dom_out[did]
            has_ui = any(_UI_PATH_RE.search(p) for p in items)
            has_entry = has_ui or any(
                "entrypoint" in sym and sym["entrypoint"]["kind"] in {"http", "cli", "ui", "mcp"}
                for p in items for sym in symbols_by_path.get(p, ())
            ) or any(_ENTRY_STEM_RE.match(Path(p).stem) for p in items)
            if (has_entry and out_w > 0 and out_w >= in_w * 1.6) or (in_w == 0 and out_w > 0):
                entry_ids.add(did)

        remaining = [d for d in prod_domains if d[0] not in entry_ids]
        if not remaining:
            remaining = list(prod_domains)
            entry_ids.clear()

        # Rank remaining production domains by hub centrality (rewarding domains that
        # BOTH receive upstream calls and orchestrate downstream modules above pure leaves).
        ranked = sorted(
            remaining,
            key=lambda d: (
                -(
                    dom_in[d[0]] * 2.0
                    + min(dom_in[d[0]], dom_out[d[0]]) * 2.5
                    + dom_internal[d[0]] * 0.25
                    + math.log1p(len(d[2]))
                ),
                d[0],
            ),
        )
        core_count = max(1, min(4, math.ceil(len(ranked) * 0.45)))
        core_ids = {d[0] for d in ranked[:core_count]}
        ext_ids = {d[0] for d in ranked[core_count:]}

    # Assemble ONLY non-empty neutral layers!
    layers: list[dict] = []
    domain_layer: dict[str, str] = {}
    rank = 0
    if entry_ids:
        has_ui_entry = any(
            _UI_PATH_RE.search(p) for did, _, items in prod_domains if did in entry_ids for p in items
        )
        layers.append({
            "id": "layer:entry",
            "title": "交互与接入层" if has_ui_entry else "入口与调度层",
            "caption": "由静态调用图自动识别：高出度入口板块，承接外部指令并驱动下游",
            "emphasis": "standard",
            "rank": rank,
        })
        for did in entry_ids:
            domain_layer[did] = "layer:entry"
        rank += 1

    if core_ids:
        layers.append({
            "id": "layer:core",
            "title": "核心主干",
            "caption": "由静态调用图自动识别：被最多模块依赖的高中心度核心板块",
            "emphasis": "primary",
            "rank": rank,
        })
        for did in core_ids:
            domain_layer[did] = "layer:core"
        rank += 1

    if ext_ids:
        layers.append({
            "id": "layer:extension",
            "title": "扩展与协同板块",
            "caption": "由静态调用图自动识别：围绕核心主干展开的业务功能与外围模块",
            "emphasis": "standard",
            "rank": rank,
        })
        for did in ext_ids:
            domain_layer[did] = "layer:extension"
        rank += 1

    if test_domains:
        layers.append({
            "id": "layer:verification",
            "title": "验证与工具支撑",
            "caption": "由静态调用图自动识别：无生产调用方的测试与回归脚本",
            "emphasis": "peripheral",
            "rank": rank,
        })
        for did, _, _ in test_domains:
            domain_layer[did] = "layer:verification"

    # 5. Build Domain & Submodule records + File Summaries.
    domains: list[dict] = []
    submodules: list[dict] = []
    file_summaries: list[dict] = []
    domain_names: dict[str, str] = {}
    layer_ranks = {layer["id"]: layer["rank"] for layer in layers}

    for did, name, items in sorted(domain_items, key=lambda d: (layer_ranks.get(domain_layer[d[0]], 9), -len(d[2]), d[0])):
        domain_names[did] = name
        if len(items) <= 6:
            sub_clusters = [(name, items)]
        else:
            sub_clusters = _cluster_flat_group(items, undirected, file_in_deg, max_clusters=4, min_cluster_size=2)

        sub_ids = []
        for idx, (sub_name, sub_paths) in enumerate(sub_clusters, start=1):
            sid = f"sub:{did}:{idx}"
            sub_ids.append(sid)
            submodules.append({
                "id": sid,
                "domainId": did,
                "name": sub_name,
                "role": _domain_role(sub_name, sub_paths, file_roles, 0, 0, is_test_dom[did]),
                "change": _change_aggregate(file_change.get(p, "unchanged") for p in sub_paths),
                "fileCount": len(sub_paths),
                "paths": sub_paths,
            })
            for p in sub_paths:
                file_summaries.append({
                    "path": p,
                    "domainId": did,
                    "submoduleId": sid,
                    "role": file_meta[p][0],
                    "detail": file_meta[p][1],
                    "change": file_change.get(p, "unchanged"),
                    "provenance": file_meta[p][2],
                    "stale": False,
                })

        domains.append({
            "id": did,
            "layerId": domain_layer[did],
            "name": name,
            "codeScope": _code_scope(items),
            "role": _domain_role(name, items, file_roles, dom_in[did], dom_out[did], is_test_dom[did]),
            "change": _change_aggregate(file_change.get(p, "unchanged") for p in items),
            "fileCount": len(items),
            "paths": items,
            "submodules": sub_ids,
        })

    # 6. Build verified inter-domain relations + cross-layer drift detection!
    boundary_alert_pairs = set()
    for alert in alerts:
        if alert["code"] in {"boundary_violation", "sensitive_direct_dependency"} and len(alert["anchors"]) >= 2:
            a_dom = path_to_domain.get(alert["anchors"][0]["path"])
            b_dom = path_to_domain.get(alert["anchors"][1]["path"])
            if a_dom and b_dom and a_dom != b_dom:
                boundary_alert_pairs.add((a_dom, b_dom))

    relations: list[dict] = []
    drift_alerts: list[str] = []
    edges_by_src: dict[str, list[tuple[str, dict]]] = defaultdict(list)
    for (sd, dd), rec in dom_edges.items():
        edges_by_src[sd].append((dd, rec))

    kept_pairs: set[tuple[str, str]] = set()
    for sd, out_list in edges_by_src.items():
        out_list.sort(key=lambda item: (-item[1]["weight"], item[0]))
        for dd, rec in out_list[:4]:
            kept_pairs.add((sd, dd))
    for (sd, dd), rec in dom_edges.items():
        if "added" in rec["changes"] or (sd, dd) in boundary_alert_pairs:
            kept_pairs.add((sd, dd))

    for sd, dd in sorted(kept_pairs):
        rec = dom_edges[(sd, dd)]
        ch = _change_aggregate(rec["changes"])
        src_rank = layer_ranks.get(domain_layer[sd], 1)
        dst_rank = layer_ranks.get(domain_layer[dd], 1)
        in_boundary_alert = (sd, dd) in boundary_alert_pairs
        is_cross_layer_new = ch == "added" and not is_test_dom[sd] and abs(src_rank - dst_rank) >= 2
        is_drift = in_boundary_alert or is_cross_layer_new
        if is_drift:
            preset = "new_drift"
            if in_boundary_alert and not is_cross_layer_new:
                label = f"边界敏感 ({rec['calls'] or rec['imports']})"
                drift_alerts.append(
                    f"检测到边界敏感依赖：「{domain_names[sd]}」→「{domain_names[dd]}」，请确认是否符合架构边界。"
                )
            else:
                label = f"越层调用 ({rec['calls'] or rec['imports']})"
                drift_alerts.append(
                    f"检测到跨层新连线：「{domain_names[sd]}」→「{domain_names[dd]}」，请确认是否符合架构边界。"
                )
        elif is_test_dom[sd]:
            preset = "verifies"
            label = f"回归校验 ({rec['calls'] or rec['imports']})"
        elif dd in core_ids and sd in ext_ids:
            preset = "extends"
            label = f"依托调用 ({rec['calls'] or rec['imports']})"
        elif _DATA_STEM_RE.search(domain_names[dd]):
            preset = "feeds"
            label = f"数据读写 ({rec['calls'] or rec['imports']})"
        else:
            preset = "drives"
            label = f"调用驱动 ({rec['calls'] or rec['imports']})"
        rel = {
            "from": sd,
            "to": dd,
            "label": label,
            "preset": preset,
            "weight": max(1, rec["weight"]),
            "change": ch,
            "provenance": "structure",
        }
        if is_drift:
            rel["drift"] = True
        relations.append(rel)

    flows = _auto_logic_flows(
        "layered", live_code_paths, path_to_domain, domain_names,
        symbols_by_path, sym_by_id, edges, file_roles, plane.get("steps", ()), alerts,
    )
    if ai_overlay and ai_overlay.get("flows"):
        flows = _verify_ai_flows(ai_overlay["flows"], "layered", live_set, file_fp, path_to_domain, sym_by_id, edges) + flows

    layer_names = " → ".join(layer["title"] for layer in layers)
    result = {
        "mode": "layered",
        "provenance": "structure",
        "stale": False,
        "summary": f"静态调用图自动划定 {len(layers)} 层（{layer_names}），共 {len(domains)} 板块、{len(live_code_paths)} 文件。",
        "driftAlerts": drift_alerts,
        "layers": layers,
        "domains": domains,
        "submodules": submodules,
        "relations": relations,
        "fileSummaries": sorted(file_summaries, key=lambda x: x["path"]),
        "flows": flows,
    }
    if refinements:
        result = _apply_refinements(
            result, refinements, live_set, file_fp, file_change, file_edges, undirected, file_in_deg, file_meta,
        )
    return result


def _flow_edges(edges, symbols):
    by_path = defaultdict(set)
    for edge in edges:
        if edge.get("change") == "removed":
            continue
        source, target = symbols.get(edge["source"]), symbols.get(edge["target"])
        if source and target:
            by_path[source["path"], target["path"]].add((edge["source"], edge["target"]))
    return by_path


def _supports_flow_step(previous, step, by_path):
    if previous is None:
        return False
    source, target = previous.get("symbolId"), step.get("symbolId")
    return any(
        (source is None or source == from_id) and (target is None or target == to_id)
        for from_id, to_id in by_path.get((previous["path"], step["path"]), ())
    )


def _verify_ai_flows(
    raw_flows,
    mode: str,
    live_set: set[str],
    file_fp: dict[str, str],
    path_to_domain: dict[str, str],
    sym_by_id: dict[str, dict],
    edges: list[dict],
) -> list[dict]:
    """Retain AI descriptions, and draw only live, source-backed dependencies."""
    if not raw_flows:
        return []
    by_path = _flow_edges(edges, sym_by_id)
    verified = []
    for entry in raw_flows:
        flow = entry.get("flow", entry)
        recorded_fp = entry.get("fingerprints") or {}
        steps = []
        previous = None
        valid_flow = True
        for idx, raw_step in enumerate(flow.get("steps", ()), start=1):
            path = raw_step.get("path")
            if path not in live_set:
                valid_flow = False
                break
            sym_id = raw_step.get("symbolId")
            symbol = sym_by_id.get(sym_id)
            if not symbol or symbol["path"] != path or symbol.get("change") == "removed":
                sym_id = None
            step_obj = {
                "num": idx,
                "title": raw_step["title"],
                "path": path,
                "input": raw_step["input"],
                "action": raw_step["action"],
                "output": raw_step["output"],
                "branches": [
                    {"cond": b["cond"], "outcome": b["outcome"], "tone": b["tone"]}
                    for b in raw_step.get("branches", ())
                ],
            }
            if sym_id:
                step_obj["symbolId"] = sym_id
            dom_id = path_to_domain.get(path)
            if mode == "layered" and dom_id:
                step_obj["domainId"] = dom_id
                source_domain = path_to_domain.get(previous["path"]) if previous else None
                if source_domain and source_domain != dom_id and _supports_flow_step(previous, raw_step, by_path):
                    step_obj.update(edgeFrom=source_domain, edgeLabel="静态依赖")
            steps.append(step_obj)
            previous = raw_step
        if not valid_flow or not steps:
            continue
        stale = bool(recorded_fp) and any(file_fp.get(p) != digest for p, digest in recorded_fp.items())
        verified.append({
            "id": flow["id"],
            "name": flow["name"],
            "trigger": flow["trigger"],
            "provenance": "ai_report",
            "stale": stale,
            "steps": steps,
        })
    return verified


def _apply_ai_architecture(
    record: dict,
    ai_flows,
    live_code_paths: list[str],
    file_fp: dict[str, str],
    file_change: dict[str, str],
    file_edges: dict[tuple[str, str], dict],
    file_meta: dict[str, tuple[str, str, str]],
    symbols_by_path: dict[str, list[dict]],
    sym_by_id: dict[str, dict],
    edges: list[dict],
    steps: list[dict],
    alerts: list[dict],
) -> dict | None:
    """Project an Agent-authored neutral layer architecture, strictly verified against live paths & static edges."""
    spec = record.get("architecture", record)
    recorded_fp = record.get("fingerprints") or {}
    live_set = set(live_code_paths)

    raw_layers = spec.get("layers", [])
    raw_domains = spec.get("domains", [])
    if not raw_domains:
        return None

    mode = spec.get("mode") or ("flat" if not raw_layers else "layered")
    layers = [
        {
            "id": layer["id"],
            "title": layer["title"],
            "emphasis": layer.get("emphasis", "standard"),
            "rank": int(layer.get("rank", idx)),
            **({"caption": layer["caption"]} if layer.get("caption") else {}),
        }
        for idx, layer in enumerate(raw_layers)
    ]
    valid_layer_ids = {layer["id"] for layer in layers}
    if mode == "layered" and not valid_layer_ids:
        mode = "flat"

    # Keep ONLY real live paths; never admit fabricated files!
    assigned_paths: set[str] = set()
    domain_paths: dict[str, list[str]] = {}
    domain_meta: dict[str, dict] = {}
    for dom in raw_domains:
        did = dom["id"]
        lid = dom.get("layerId", "layer:flat")
        if mode == "layered" and lid not in valid_layer_ids:
            continue
        real_paths = sorted(p for p in dom.get("paths", ()) if p in live_set and p not in assigned_paths)
        if not real_paths:
            continue
        assigned_paths.update(real_paths)
        domain_paths[did] = real_paths
        domain_meta[did] = dict(dom, layerId=lid)

    if not domain_paths:
        return None

    # Auto-attach newly grown / unassigned live files into their strongest statically-connected domain!
    unassigned = [p for p in live_code_paths if p not in assigned_paths]
    if unassigned:
        assigned_to_domain = {fp: did for did, plist in domain_paths.items() for fp in plist}
        for p in unassigned:
            scores: Counter[str] = Counter()
            for (sp, dp), rec in file_edges.items():
                if sp == p and dp in assigned_to_domain:
                    scores[assigned_to_domain[dp]] += rec["weight"]
                elif dp == p and sp in assigned_to_domain:
                    scores[assigned_to_domain[sp]] += rec["weight"]
            if scores:
                target_did = min(scores.items(), key=lambda kv: (-kv[1], kv[0]))[0]
            else:
                parent = str(Path(p).parent)
                target_did = max(
                    domain_paths.keys(),
                    key=lambda did: (sum(1 for existing in domain_paths[did] if str(Path(existing).parent) == parent), -len(domain_paths[did])),
                )
            domain_paths[target_did].append(p)
            domain_paths[target_did].sort()
            assigned_paths.add(p)
            assigned_to_domain[p] = target_did

    path_to_domain = {p: did for did, plist in domain_paths.items() for p in plist}
    domain_names = {did: meta["name"] for did, meta in domain_meta.items()}

    # Build submodules (verified against real paths) + attach remaining domain files cleanly.
    raw_subs = spec.get("submodules", [])
    submodules: list[dict] = []
    subs_by_domain: dict[str, list[str]] = defaultdict(list)
    path_to_sub: dict[str, str] = {}
    for sub in raw_subs:
        did = sub.get("domainId")
        if did not in domain_paths:
            continue
        dom_set = set(domain_paths[did])
        real_paths = sorted(p for p in sub.get("paths", ()) if p in dom_set and p not in path_to_sub)
        if not real_paths:
            continue
        sid = sub["id"]
        subs_by_domain[did].append(sid)
        for p in real_paths:
            path_to_sub[p] = sid
        submodules.append({
            "id": sid,
            "domainId": did,
            "name": sub["name"],
            "role": sub.get("role") or sub["name"],
            "change": _change_aggregate(file_change.get(p, "unchanged") for p in real_paths),
            "fileCount": len(real_paths),
            "paths": real_paths,
        })

    for did, plist in domain_paths.items():
        leftover = [p for p in plist if p not in path_to_sub]
        if leftover:
            sid = f"sub:{did}:auto"
            subs_by_domain[did].append(sid)
            for p in leftover:
                path_to_sub[p] = sid
            submodules.append({
                "id": sid,
                "domainId": did,
                "name": "新增与扩展零件" if any(file_change.get(p) == "added" for p in leftover) else domain_meta[did]["name"],
                "role": "自动归入的同板块真实代码文件",
                "change": _change_aggregate(file_change.get(p, "unchanged") for p in leftover),
                "fileCount": len(leftover),
                "paths": leftover,
            })

    domains = []
    for did, meta in domain_meta.items():
        plist = domain_paths[did]
        dom_rec = {
            "id": did,
            "layerId": meta["layerId"],
            "name": meta["name"],
            "codeScope": meta.get("codeScope") or _code_scope(plist),
            "role": meta["role"],
            "change": _change_aggregate(file_change.get(p, "unchanged") for p in plist),
            "fileCount": len(plist),
            "paths": plist,
            "submodules": subs_by_domain[did],
        }
        if meta.get("demoted"):
            dom_rec["demoted"] = True
        if meta.get("splitFrom"):
            dom_rec["splitFrom"] = meta["splitFrom"]
        domains.append(dom_rec)

    # Verify inter-domain edges against REAL static call/import edges!
    real_dom_edges: dict[tuple[str, str], dict] = {}
    for (sp, dp), rec in file_edges.items():
        sd, dd = path_to_domain.get(sp), path_to_domain.get(dp)
        if sd and dd and sd != dd:
            entry = real_dom_edges.setdefault((sd, dd), {"weight": 0, "changes": set()})
            entry["weight"] += rec["weight"]
            entry["changes"].update(rec["changes"])

    ai_rel_map = {
        (rel["from"], rel["to"]): rel
        for rel in spec.get("relations", ())
        if (rel.get("from"), rel.get("to")) in real_dom_edges
    }
    layer_ranks = {layer["id"]: layer["rank"] for layer in layers}
    relations: list[dict] = []
    drift_alerts: list[str] = []

    for (sd, dd), rec in sorted(real_dom_edges.items()):
        ch = _change_aggregate(rec["changes"])
        ai_rel = ai_rel_map.get((sd, dd))
        src_rank = layer_ranks.get(domain_meta[sd]["layerId"], 0)
        dst_rank = layer_ranks.get(domain_meta[dd]["layerId"], 0)
        is_drift = ai_rel is None and ch == "added" and abs(src_rank - dst_rank) >= 1
        if ai_rel:
            rel_obj = {
                "from": sd,
                "to": dd,
                "label": ai_rel["label"],
                "preset": ai_rel.get("preset", "drives"),
                "weight": max(1, rec["weight"]),
                "change": ch,
                "provenance": "ai_report",
            }
        elif is_drift or rec["weight"] >= 3:
            rel_obj = {
                "from": sd,
                "to": dd,
                "label": "新增跨层连线" if is_drift else f"静态调用 ({rec['weight']})",
                "preset": "new_drift" if is_drift else "drives",
                "weight": max(1, rec["weight"]),
                "change": ch,
                "provenance": "structure",
            }
            if is_drift:
                rel_obj["drift"] = True
                drift_alerts.append(
                    f"架构走向提醒：「{domain_names[sd]}」本轮新拉出一条指向「{domain_names[dd]}」的跨层连线，请确认是否符合预期。"
                )
        else:
            continue
        relations.append(rel_obj)

    ai_file_roles = {row["path"]: row for row in spec.get("fileRoles", ()) if row.get("path") in live_set}
    file_summaries: list[dict] = []
    any_stale = bool(recorded_fp) and any(file_fp.get(p) != digest for p, digest in recorded_fp.items())
    for p in live_code_paths:
        ai_row = ai_file_roles.get(p)
        if ai_row:
            fp_stale = p in recorded_fp and file_fp.get(p) != recorded_fp[p]
            summary_row = {
                "path": p,
                "domainId": path_to_domain[p],
                "submoduleId": path_to_sub[p],
                "role": ai_row["role"],
                "change": file_change.get(p, "unchanged"),
                "provenance": "ai_report",
                "stale": fp_stale,
            }
            if ai_row.get("detail"):
                summary_row["detail"] = ai_row["detail"]
        else:
            summary_row = {
                "path": p,
                "domainId": path_to_domain[p],
                "submoduleId": path_to_sub[p],
                "role": file_meta[p][0],
                "detail": file_meta[p][1],
                "change": file_change.get(p, "unchanged"),
                "provenance": file_meta[p][2],
                "stale": False,
            }
        file_summaries.append(summary_row)

    file_roles = {row["path"]: row["role"] for row in file_summaries}
    verified_flows = _verify_ai_flows(ai_flows, mode, live_set, file_fp, path_to_domain, sym_by_id, edges)
    auto_flows = _auto_logic_flows(
        mode, live_code_paths, path_to_domain, domain_names,
        symbols_by_path, sym_by_id, edges, file_roles, steps, alerts,
    )
    flows = verified_flows + [f for f in auto_flows if f["id"] not in {vf["id"] for vf in verified_flows}]

    # Prune any empty layers that ended up with 0 real domains after verification.
    active_layers = {d["layerId"] for d in domains}
    layers = [layer for layer in layers if layer["id"] in active_layers]

    return {
        "mode": mode,
        "provenance": "ai_report",
        "stale": any_stale,
        "summary": spec.get("summary") or f"由 Agent 定制的 {len(layers) or 1} 层架构视图（宿主已核验 {len(live_code_paths)} 个真实文件）。",
        "driftAlerts": drift_alerts,
        "layers": layers,
        "domains": domains,
        "submodules": submodules,
        "relations": relations,
        "fileSummaries": file_summaries,
        "flows": flows,
    }


def _nonempty_str(value, label: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{label} must be a non-empty string.")
    return value.strip()


def _array(value, key, label):
    items = value.get(key, [])
    if not isinstance(items, list):
        raise ValueError(f"{label} must be an array.")
    return items


def validate_architecture_input(spec: dict, snapshot) -> tuple[dict, dict[str, str]]:
    """Strictly host-verify an AI-authored neutral layer architecture against the live snapshot.

    Rejects any fabricated file paths, empty domains, or relations without backing static edges.
    Returns (normalized_spec, recorded_fingerprints).
    """
    if not isinstance(spec, dict):
        raise ValueError("architecture must be an object.")
    live_files = snapshot.files
    mode = spec.get("mode", "layered")
    if not isinstance(mode, str) or mode not in {"layered", "flat"}:
        raise ValueError("architecture.mode must be 'layered' or 'flat'.")

    raw_layers = spec.get("layers", [])
    if not isinstance(raw_layers, list):
        raise ValueError("architecture.layers must be an array.")
    layers = []
    layer_ids: set[str] = set()
    for idx, item in enumerate(raw_layers):
        if not isinstance(item, dict):
            raise ValueError(f"architecture.layers[{idx}] must be an object.")
        lid = _nonempty_str(item.get("id"), f"layers[{idx}].id")
        if lid in layer_ids:
            raise ValueError(f"Duplicate layer id: {lid}")
        layer_ids.add(lid)
        emphasis = item.get("emphasis", "standard")
        if not isinstance(emphasis, str) or emphasis not in {"primary", "standard", "peripheral"}:
            raise ValueError(f"layers[{idx}].emphasis must be primary, standard, or peripheral.")
        layer_obj = {
            "id": lid,
            "title": _nonempty_str(item.get("title"), f"layers[{idx}].title"),
            "emphasis": emphasis,
            "rank": int(item.get("rank", idx)) if isinstance(item.get("rank", idx), int) and not isinstance(item.get("rank", idx), bool) and item.get("rank", idx) >= 0 else idx,
        }
        if item.get("caption"):
            layer_obj["caption"] = _nonempty_str(item["caption"], f"layers[{idx}].caption")
        layers.append(layer_obj)

    raw_domains = spec.get("domains")
    if not isinstance(raw_domains, list) or not raw_domains:
        raise ValueError("architecture.domains must be a non-empty array.")
    domains = []
    domain_ids: set[str] = set()
    domain_path_map: dict[str, set[str]] = {}
    referenced_paths: set[str] = set()
    for idx, item in enumerate(raw_domains):
        if not isinstance(item, dict):
            raise ValueError(f"domains[{idx}] must be an object.")
        did = _nonempty_str(item.get("id"), f"domains[{idx}].id")
        if did in domain_ids:
            raise ValueError(f"Duplicate domain id: {did}")
        domain_ids.add(did)
        lid = _nonempty_str(item.get("layerId", "layer:flat"), f"domains[{idx}].layerId")
        if mode == "layered" and layer_ids and lid not in layer_ids:
            raise ValueError(f"domains[{idx}].layerId {lid!r} does not match any declared layer.")
        paths = item.get("paths")
        if not isinstance(paths, list) or not paths:
            raise ValueError(f"domains[{idx}].paths must be a non-empty array of real project paths.")
        clean_paths = []
        for p in paths:
            if not isinstance(p, str) or p not in live_files:
                raise ValueError(f"domains[{idx}] references unknown path outside snapshot: {p!r}")
            if p not in clean_paths:
                clean_paths.append(p)
        referenced_paths.update(clean_paths)
        domain_path_map[did] = set(clean_paths)
        dom_obj = {
            "id": did,
            "layerId": lid,
            "name": _nonempty_str(item.get("name"), f"domains[{idx}].name"),
            "role": _nonempty_str(item.get("role"), f"domains[{idx}].role"),
            "paths": sorted(clean_paths),
        }
        if item.get("codeScope"):
            dom_obj["codeScope"] = _nonempty_str(item["codeScope"], f"domains[{idx}].codeScope")
        if item.get("demoted") is True:
            dom_obj["demoted"] = True
        elif item.get("demoted") is not None and not isinstance(item.get("demoted"), bool):
            raise ValueError(f"domains[{idx}].demoted must be boolean.")
        if item.get("splitFrom"):
            dom_obj["splitFrom"] = _nonempty_str(item["splitFrom"], f"domains[{idx}].splitFrom")
        domains.append(dom_obj)

    submodules = []
    for idx, item in enumerate(_array(spec, "submodules", "architecture.submodules")):
        if not isinstance(item, dict):
            raise ValueError(f"submodules[{idx}] must be an object.")
        did = _nonempty_str(item.get("domainId"), f"submodules[{idx}].domainId")
        if did not in domain_path_map:
            raise ValueError(f"submodules[{idx}].domainId {did!r} does not exist.")
        paths = item.get("paths")
        if not isinstance(paths, list) or not paths:
            raise ValueError(f"submodules[{idx}].paths must be non-empty.")
        clean_paths = []
        for p in paths:
            if not isinstance(p, str) or p not in domain_path_map[did]:
                raise ValueError(f"submodules[{idx}] path {p!r} does not belong to domain {did!r}.")
            if p not in clean_paths:
                clean_paths.append(p)
        submodules.append({
            "id": _nonempty_str(item.get("id"), f"submodules[{idx}].id"),
            "domainId": did,
            "name": _nonempty_str(item.get("name"), f"submodules[{idx}].name"),
            "role": _nonempty_str(item.get("role", item.get("name")), f"submodules[{idx}].role"),
            "paths": sorted(clean_paths),
        })

    # Verify every AI-declared relation is backed by >= 1 real static edge in snapshot!
    sym_path = {node["id"]: node["path"] for node in snapshot.nodes}
    path_to_dom = {p: did for did, pset in domain_path_map.items() for p in pset}
    real_dom_pairs = set()
    for edge in snapshot.edges:
        sp = sym_path.get(edge["source"])
        dp = sym_path.get(edge["target"])
        sd, dd = path_to_dom.get(sp), path_to_dom.get(dp)
        if sd and dd and sd != dd:
            real_dom_pairs.add((sd, dd))

    relations = []
    for idx, item in enumerate(_array(spec, "relations", "architecture.relations")):
        if not isinstance(item, dict):
            raise ValueError(f"relations[{idx}] must be an object.")
        src = _nonempty_str(item.get("from"), f"relations[{idx}].from")
        dst = _nonempty_str(item.get("to"), f"relations[{idx}].to")
        if (src, dst) not in real_dom_pairs:
            raise ValueError(f"relations[{idx}] ({src} -> {dst}) has no backing static code edge.")
        preset = item.get("preset", "drives")
        if not isinstance(preset, str) or preset not in {"drives", "feeds", "extends", "verifies", "new_drift"}:
            raise ValueError(f"relations[{idx}].preset is not recognized: {preset!r}")
        relations.append({
            "from": src,
            "to": dst,
            "label": _nonempty_str(item.get("label"), f"relations[{idx}].label"),
            "preset": preset,
        })

    file_roles = []
    for idx, item in enumerate(_array(spec, "fileRoles", "architecture.fileRoles")):
        if not isinstance(item, dict):
            raise ValueError(f"fileRoles[{idx}] must be an object.")
        p = _nonempty_str(item.get("path"), f"fileRoles[{idx}].path")
        if p not in live_files:
            raise ValueError(f"fileRoles[{idx}] references unknown path: {p!r}")
        referenced_paths.add(p)
        row = {"path": p, "role": _nonempty_str(item.get("role"), f"fileRoles[{idx}].role")}
        if item.get("detail"):
            row["detail"] = _nonempty_str(item["detail"], f"fileRoles[{idx}].detail")
        file_roles.append(row)

    normalized = {
        "mode": mode,
        "layers": layers,
        "domains": domains,
        "submodules": submodules,
        "relations": relations,
        "fileRoles": file_roles,
    }
    if spec.get("summary"):
        normalized["summary"] = _nonempty_str(spec["summary"], "architecture.summary")
    fingerprints = {p: live_files[p] for p in sorted(referenced_paths)}
    return normalized, fingerprints


def validate_flow_input(flow: dict, snapshot) -> tuple[dict, dict[str, str]]:
    """Check source references and explicit transitions in an AI interpretation."""
    if not isinstance(flow, dict):
        raise ValueError("flow must be an object.")
    live_files = snapshot.files
    sym_by_id = {node["id"]: node for node in snapshot.nodes}
    raw_steps = flow.get("steps")
    if not isinstance(raw_steps, list) or not raw_steps:
        raise ValueError("flow.steps must be a non-empty array.")

    steps = []
    referenced_paths: set[str] = set()
    by_path = None
    for idx, item in enumerate(raw_steps, start=1):
        if not isinstance(item, dict):
            raise ValueError(f"flow.steps[{idx - 1}] must be an object.")
        p = _nonempty_str(item.get("path"), f"steps[{idx - 1}].path")
        if p not in live_files:
            raise ValueError(f"steps[{idx - 1}] references unknown path outside snapshot: {p!r}")
        referenced_paths.add(p)
        sym_id = item.get("symbolId")
        if sym_id is not None:
            sym_id = _nonempty_str(sym_id, f"steps[{idx - 1}].symbolId")
            sym = sym_by_id.get(sym_id)
            if sym is None or sym["path"] != p:
                raise ValueError(f"steps[{idx - 1}].symbolId {sym_id!r} does not exist in {p!r}.")
        branches = []
        for bidx, branch in enumerate(_array(item, "branches", f"steps[{idx - 1}].branches")):
            if not isinstance(branch, dict):
                raise ValueError(f"steps[{idx - 1}].branches[{bidx}] must be an object.")
            tone = branch.get("tone", "primary")
            if not isinstance(tone, str) or tone not in {"primary", "success", "warning"}:
                raise ValueError(f"Invalid branch tone: {tone!r}")
            branches.append({
                "cond": _nonempty_str(branch.get("cond"), f"branches[{bidx}].cond"),
                "outcome": _nonempty_str(branch.get("outcome"), f"branches[{bidx}].outcome"),
                "tone": tone,
            })
        step_obj = {
            "num": idx,
            "title": _nonempty_str(item.get("title"), f"steps[{idx - 1}].title"),
            "path": p,
            "input": _nonempty_str(item.get("input"), f"steps[{idx - 1}].input"),
            "action": _nonempty_str(item.get("action"), f"steps[{idx - 1}].action"),
            "output": _nonempty_str(item.get("output"), f"steps[{idx - 1}].output"),
            "branches": branches,
        }
        if sym_id:
            step_obj["symbolId"] = sym_id
        if "edgeFrom" in item or "edgeLabel" in item:
            if by_path is None:
                by_path = _flow_edges(snapshot.edges, sym_by_id)
            if not _supports_flow_step(steps[-1] if steps else None, step_obj, by_path):
                raise ValueError(f"steps[{idx - 1}] has no backing static code edge from the preceding step.")
        # Domain IDs and line endpoints are projected from the measured graph.
        steps.append(step_obj)

    normalized = {
        "id": _nonempty_str(flow.get("id"), "flow.id"),
        "name": _nonempty_str(flow.get("name"), "flow.name"),
        "trigger": _nonempty_str(flow.get("trigger"), "flow.trigger"),
        "steps": steps,
    }
    fingerprints = {p: live_files[p] for p in sorted(referenced_paths)}
    return normalized, fingerprints


def validate_refinement_input(refinement: dict, snapshot) -> tuple[dict, dict[str, str]]:
    """Strictly host-verify an incremental domain split/merge/demote/restore command."""
    if not isinstance(refinement, dict):
        raise ValueError("refinement must be an object.")
    action = refinement.get("action")
    if action not in {"split", "merge", "demote", "restore"}:
        raise ValueError("refinement.action must be one of: split, merge, demote, restore.")
    domain_id = _nonempty_str(refinement.get("domainId"), "refinement.domainId")
    live_files = snapshot.files

    if action != "split":
        return {"action": action, "domainId": domain_id}, {}

    raw_groups = refinement.get("groups")
    if not isinstance(raw_groups, list) or len(raw_groups) < 2:
        raise ValueError("refinement.groups must contain at least 2 sub-domain groups when action is 'split'.")
    groups = []
    seen_ids: set[str] = set()
    seen_paths: set[str] = set()
    for idx, item in enumerate(raw_groups):
        if not isinstance(item, dict):
            raise ValueError(f"groups[{idx}] must be an object.")
        gid = _nonempty_str(item.get("id"), f"groups[{idx}].id")
        if gid in seen_ids:
            raise ValueError(f"Duplicate split group id: {gid}")
        seen_ids.add(gid)
        paths = item.get("paths")
        if not isinstance(paths, list) or not paths:
            raise ValueError(f"groups[{idx}].paths must be a non-empty array of real project paths.")
        clean_paths = []
        for p in paths:
            if not isinstance(p, str) or p not in live_files:
                raise ValueError(f"groups[{idx}] references unknown path outside snapshot: {p!r}")
            if p in seen_paths:
                raise ValueError(f"Path {p!r} is assigned to multiple split groups.")
            seen_paths.add(p)
            clean_paths.append(p)
        grp = {
            "id": gid,
            "name": _nonempty_str(item.get("name"), f"groups[{idx}].name"),
            "role": _nonempty_str(item.get("role", item.get("name")), f"groups[{idx}].role"),
            "paths": sorted(clean_paths),
        }
        if item.get("demoted") is True:
            grp["demoted"] = True
        elif item.get("demoted") is not None and not isinstance(item.get("demoted"), bool):
            raise ValueError(f"groups[{idx}].demoted must be boolean.")
        groups.append(grp)
    fingerprints = {p: live_files[p] for p in sorted(seen_paths)}
    return {"action": "split", "domainId": domain_id, "groups": groups}, fingerprints


def _apply_refinements(
    arch: dict,
    refinements,
    live_set: set[str],
    file_fp: dict[str, str],
    file_change: dict[str, str],
    file_edges: dict[tuple[str, str], dict],
    undirected: dict[str, dict[str, int]],
    file_in_deg: dict[str, int],
    file_meta: dict[str, tuple[str, str, str]],
) -> dict:
    """Apply host-verified incremental split / demote / restore refinements without mutating code logic."""
    if arch.get("mode") != "layered" or not refinements:
        return arch

    domains = [dict(d) for d in arch["domains"]]
    submodules = [dict(s) for s in arch["submodules"]]
    file_summaries = {f["path"]: dict(f) for f in arch["fileSummaries"]}
    stale = bool(arch.get("stale"))
    split_applied = False
    demote_changed = False

    # 1. Apply domain splits first so subsequent demote/restore can also target split child IDs.
    for entry in refinements:
        rec = entry.get("refinement", entry)
        if rec.get("action") != "split":
            continue
        target_id = rec["domainId"]
        target_idx = next((i for i, d in enumerate(domains) if d["id"] == target_id), None)
        if target_idx is None:
            continue
        target = domains[target_idx]
        target_paths = set(target["paths"]) & live_set
        if len(target_paths) < 2:
            continue
        existing_ids = {d["id"] for d in domains if d["id"] != target_id}
        assigned: set[str] = set()
        new_groups: list[tuple[dict, list[str]]] = []
        for grp in rec.get("groups", ()):
            gid = grp["id"]
            if gid in existing_ids:
                continue
            gpaths = sorted(p for p in grp["paths"] if p in target_paths and p not in assigned)
            if not gpaths:
                continue
            assigned.update(gpaths)
            existing_ids.add(gid)
            new_groups.append((grp, gpaths))
        if len(new_groups) < 2:
            continue

        # Auto-attach any remaining files from the original domain by strongest static edge affinity.
        leftover = sorted(target_paths - assigned)
        if leftover:
            path_to_idx = {p: idx for idx, (_, gp) in enumerate(new_groups) for p in gp}
            for p in leftover:
                scores: Counter[int] = Counter()
                for (sp, dp), erec in file_edges.items():
                    if sp == p and dp in path_to_idx:
                        scores[path_to_idx[dp]] += erec["weight"]
                    elif dp == p and sp in path_to_idx:
                        scores[path_to_idx[sp]] += erec["weight"]
                best_idx = min(scores.items(), key=lambda kv: (-kv[1], kv[0]))[0] if scores else (len(new_groups) - 1)
                new_groups[best_idx][1].append(p)
                new_groups[best_idx][1].sort()
                path_to_idx[p] = best_idx

        recorded_fp = entry.get("fingerprints") or {}
        if recorded_fp and any(file_fp.get(p) != dig for p, dig in recorded_fp.items()):
            stale = True

        # Remove old submodules of target_id and build crisp submodules for each split child domain.
        submodules = [s for s in submodules if s["domainId"] != target_id]
        replacement_domains = []
        for grp, gpaths in new_groups:
            gid = grp["id"]
            if len(gpaths) <= 6:
                sub_clusters = [(grp["name"], gpaths)]
            else:
                sub_clusters = _cluster_flat_group(gpaths, undirected, file_in_deg, max_clusters=4, min_cluster_size=2)
            sub_ids = []
            for sidx, (sname, spaths) in enumerate(sub_clusters, start=1):
                sid = f"sub:{gid}:{sidx}"
                sub_ids.append(sid)
                submodules.append({
                    "id": sid,
                    "domainId": gid,
                    "name": sname,
                    "role": f"共 {len(spaths)} 个文件",
                    "change": _change_aggregate(file_change.get(p, "unchanged") for p in spaths),
                    "fileCount": len(spaths),
                    "paths": spaths,
                })
                for p in spaths:
                    if p in file_summaries:
                        file_summaries[p]["domainId"] = gid
                        file_summaries[p]["submoduleId"] = sid
            child_dom = {
                "id": gid,
                "layerId": target["layerId"],
                "name": grp["name"],
                "codeScope": _code_scope(gpaths),
                "role": grp["role"],
                "change": _change_aggregate(file_change.get(p, "unchanged") for p in gpaths),
                "fileCount": len(gpaths),
                "paths": gpaths,
                "submodules": sub_ids,
                "splitFrom": target_id,
            }
            if grp.get("demoted") or target.get("demoted"):
                child_dom["demoted"] = True
            replacement_domains.append(child_dom)

        domains[target_idx:target_idx + 1] = replacement_domains
        split_applied = True

    # 2. Apply demote / restore flags cleanly in order.
    dom_by_id = {d["id"]: d for d in domains}
    for entry in refinements:
        rec = entry.get("refinement", entry)
        action = rec.get("action")
        if action not in {"demote", "restore"}:
            continue
        dom = dom_by_id.get(rec["domainId"])
        if dom is None:
            continue
        if action == "demote":
            dom["demoted"] = True
            demote_changed = True
        else:
            if dom.pop("demoted", None) is not None:
                demote_changed = True

    if not split_applied and not demote_changed:
        return arch

    # 3. If any domain was split, rebuild inter-domain relations strictly from real static file_edges.
    relations = list(arch["relations"])
    if split_applied:
        path_to_domain = {p: d["id"] for d in domains for p in d["paths"]}
        layer_ranks = {layer["id"]: layer["rank"] for layer in arch["layers"]}
        dom_layer = {d["id"]: d["layerId"] for d in domains}
        dom_names = {d["id"]: d["name"] for d in domains}
        dom_edges: dict[tuple[str, str], dict] = {}
        for (sp, dp), erec in file_edges.items():
            sd, dd = path_to_domain.get(sp), path_to_domain.get(dp)
            if not sd or not dd or sd == dd:
                continue
            item = dom_edges.setdefault((sd, dd), {"weight": 0, "calls": 0, "imports": 0, "changes": set()})
            item["weight"] += erec["weight"]
            item["calls"] += erec["calls"]
            item["imports"] += erec["imports"]
            item["changes"].update(erec["changes"])

        old_labels = {(r["from"], r["to"]): r for r in arch["relations"]}
        edges_by_src: dict[str, list[tuple[str, dict]]] = defaultdict(list)
        for (sd, dd), erec in dom_edges.items():
            edges_by_src[sd].append((dd, erec))
        kept_pairs: set[tuple[str, str]] = set()
        for sd, out_list in edges_by_src.items():
            out_list.sort(key=lambda x: (-x[1]["weight"], x[0]))
            for dd, _ in out_list[:4]:
                kept_pairs.add((sd, dd))
        for (sd, dd), erec in dom_edges.items():
            if "added" in erec["changes"]:
                kept_pairs.add((sd, dd))

        relations = []
        for sd, dd in sorted(kept_pairs):
            erec = dom_edges[(sd, dd)]
            ch = _change_aggregate(erec["changes"])
            prev = old_labels.get((sd, dd))
            if prev:
                rel_obj = dict(prev, weight=max(1, erec["weight"]), change=ch)
            else:
                src_rank = layer_ranks.get(dom_layer[sd], 1)
                dst_rank = layer_ranks.get(dom_layer[dd], 1)
                count = erec["calls"] or erec["imports"] or 1
                if _DATA_STEM_RE.search(dom_names[dd]):
                    preset, label = "feeds", f"数据读写 ({count})"
                elif src_rank > dst_rank:
                    preset, label = "extends", f"依托调用 ({count})"
                else:
                    preset, label = "drives", f"调用驱动 ({count})"
                rel_obj = {
                    "from": sd,
                    "to": dd,
                    "label": label,
                    "preset": preset,
                    "weight": max(1, erec["weight"]),
                    "change": ch,
                    "provenance": "structure",
                }
            relations.append(rel_obj)

    updated = dict(
        arch,
        provenance="ai_report",
        stale=stale,
        domains=domains,
        submodules=submodules,
        relations=relations,
        fileSummaries=sorted(file_summaries.values(), key=lambda x: x["path"]),
    )
    return updated
