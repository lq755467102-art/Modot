"""Create cross-plane alerts from explicit rules and measured code structure."""

from collections import defaultdict
from pathlib import PurePosixPath
import re

from .boundaries import DEFAULT_RULES, module_for, path_matches
from .engine import _CALL_EDGES, Snapshot, anchor_for


_CHANGED = frozenset({"added", "modified"})
_READONLY_EFFECTS = frozenset({"file_write", "database_write", "network"})
_SENSITIVE_EFFECTS = frozenset({"credential_read", "process"})
_SENSITIVE_NAME = re.compile(
    r"(?:^|[^a-z0-9])"
    r"(?:credentials?|raw[_-]?cookies?|login[_-]?state|private[_-]?keys?|"
    r"api[_-]?keys?|api[_-]?tokens?|access[_-]?tokens?)"
    r"(?:$|[^a-z0-9])"
)


def _call_graph(snapshot, edge_kinds=_CALL_EDGES):
    nodes = {node["id"]: node for node in snapshot.nodes}
    downstream = defaultdict(set)
    connected = set()
    for edge in snapshot.edges:
        source, target = edge["source"], edge["target"]
        if edge["kind"] in edge_kinds and source in nodes and target in nodes:
            downstream[source].add(target)
            if source != target:
                connected.update((source, target))
    return nodes, downstream, connected


def _reachable(downstream, symbol_ids):
    seen = set(symbol_ids)
    pending = list(seen)
    while pending:
        for target in downstream.get(pending.pop(), ()):
            if target not in seen:
                seen.add(target)
                pending.append(target)
    return seen


def reachable_symbols(snapshot: Snapshot, symbol_ids, *, include_imports=False) -> set[str]:
    """Include statically resolved data dependencies when checking source freshness."""
    kinds = _CALL_EDGES | {"import"} if include_imports else _CALL_EDGES
    _, downstream, _ = _call_graph(snapshot, kinds)
    return _reachable(downstream, symbol_ids)


def _denies(rule, source_module, target_module, target_path):
    if rule["from"] != source_module:
        return False
    if "to" in rule:
        return rule["to"] == target_module
    return path_matches(target_path, rule["toPath"])


def _dependency_warning(rules, source_module, target_module, target_path):
    if any(_denies(rule, source_module, target_module, target_path) for rule in rules["deny"]):
        return "项目边界规则明确禁止此依赖"
    if (
        rules["allow"] is not None and source_module and target_module and source_module != target_module
        and not any(rule["from"] == source_module and rule["to"] == target_module
                    for rule in rules["allow"])
    ):
        return "项目白名单未允许此跨模块依赖"
    return None


def _is_sensitive(node, rules):
    if _SENSITIVE_EFFECTS.intersection(node["effects"]):
        return True
    if any(path_matches(node["path"], prefix) for row in rules["sensitive"] for prefix in row["paths"]):
        return True
    stem = PurePosixPath(node["path"]).stem
    name = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", "_", f"{stem}/{node['qualifiedName']}")
    return bool(_SENSITIVE_NAME.search(name.casefold()))


def _edge_anchors(edge, source, target, snapshot):
    caller = anchor_for(source, snapshot)
    if edge["path"] == source["path"] and source["startLine"] <= edge["line"] <= source["endLine"]:
        caller.update(startLine=edge["line"], endLine=edge["line"])
    return [caller, anchor_for(target, snapshot)]


def _edge_alerts(delta, snapshot, nodes):
    rules = snapshot.rules
    current_edges = {
        (edge["source"], edge["target"], edge["kind"], edge["path"], edge["line"])
        for edge in snapshot.edges
    }
    module_names = {node["path"]: module_for(rules, node["path"]) for node in nodes.values()}
    for edge in delta["codeGraph"]["edges"]:
        if edge["change"] not in _CHANGED or edge["kind"] == "export":
            continue
        key = (edge["source"], edge["target"], edge["kind"], edge["path"], edge["line"])
        if key not in current_edges:
            continue
        source, target = nodes.get(edge["source"]), nodes.get(edge["target"])
        if source is None or target is None:
            continue
        source_module, target_module = module_names[source["path"]], module_names[target["path"]]
        warning = _dependency_warning(rules, source_module, target_module, target["path"])
        if warning is not None:
            yield _alert("boundary_violation", _edge_anchors(edge, source, target, snapshot), warning)
        if (
            source["path"] != target["path"]
            and (source_module is None or source_module != target_module)
            and _is_sensitive(target, rules)
        ):
            yield _alert("sensitive_direct_dependency", _edge_anchors(edge, source, target, snapshot))


def _actual_entrypoint(node):
    return node.get("entrypoint", {}).get("kind") in {"http", "cli", "ui", "mcp", "task_core"}


def _known_anchor(anchor, nodes):
    target = nodes.get(anchor["symbolId"])
    return target is not None and target["path"] == anchor["path"]


def _step_symbols(step, nodes):
    return {anchor["symbolId"] for anchor in step["codeAnchors"] if _known_anchor(anchor, nodes)}


def _linked_anchors(downstream, symbols):
    neighbours = defaultdict(set)
    for symbol in sorted(symbols):
        for related in _reachable(downstream, (symbol,)).intersection(symbols) - {symbol}:
            neighbours[symbol].add(related)
            neighbours[related].add(symbol)
    return _reachable(neighbours, (min(symbols),)) == symbols


def _alert(code, anchors, message=None):
    return {"code": code, "message": message or DEFAULT_RULES[code], "anchors": anchors}


def _step_alerts(snapshot, steps, nodes, downstream, connected):
    for step in steps:
        anchors = step["codeAnchors"]
        symbols = _step_symbols(step, nodes)
        missing = [anchor for anchor in anchors if not _known_anchor(anchor, nodes)]
        if missing:
            yield _alert("unwired_step", missing)
        elif len(symbols) == 1:
            symbol = next(iter(symbols))
            if symbol not in connected and not _actual_entrypoint(nodes[symbol]):
                yield _alert("unwired_step", [anchor_for(nodes[symbol], snapshot)])
        elif len(symbols) > 1 and not _linked_anchors(downstream, symbols):
            yield _alert("unwired_step", [anchor_for(nodes[symbol], snapshot) for symbol in sorted(symbols)])

        if {"read_only", "readonly"}.intersection(step["riskTags"]):
            effect_nodes = [
                anchor_for(nodes[symbol], snapshot)
                for symbol in sorted(_reachable(downstream, symbols))
                if _READONLY_EFFECTS.intersection(nodes[symbol]["effects"])
            ]
            if effect_nodes:
                yield _alert("readonly_side_effect", effect_nodes)
        if step["status"] == "stale":
            yield _alert("stale_verification", step["receipt"]["verifiedAnchors"])


def _alert_key(alert):
    anchors = tuple(
        (a["path"], a["symbolId"], a["startLine"], a["endLine"], a["sha256"])
        for a in alert["anchors"]
    )
    return alert["code"], anchors, alert["message"]


def consistency_alerts(delta: dict, snapshot: Snapshot, steps: list[dict]) -> list[dict]:
    """Report rule violations and gaps using the same verified snapshot as the delta."""
    nodes, downstream, connected = _call_graph(snapshot)
    bound = {symbol for step in steps for symbol in _step_symbols(step, nodes)}
    alerts = list(_edge_alerts(delta, snapshot, nodes))
    alerts.extend(_step_alerts(snapshot, steps, nodes, downstream, connected))
    for symbol in delta["codeGraph"]["orphanSymbols"]:
        node = nodes.get(symbol)
        if node and symbol not in bound and symbol not in connected and not _actual_entrypoint(node):
            alerts.append(_alert("orphan_export", [anchor_for(node, snapshot)]))
    keyed = {_alert_key(alert): alert for alert in alerts}
    return [keyed[key] for key in sorted(keyed)]
