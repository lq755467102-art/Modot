"""Read original project check receipts, including retained Atlas observations."""

from collections import defaultdict
import json
from pathlib import Path

from . import action_review, code_service as C, evidence, index, workbench as W


def _path(authority):
    root = Path(authority["path"])
    cache = (index.db_path(root).parent / "atlas-observations").resolve()
    if cache.is_relative_to(root):
        raise W.Problem("atlas_cache_scope", "图谱记录目录必须在项目之外", 403)
    key = W.digest(json.dumps([authority["conversationId"], authority["resourceId"], str(root)],
                             ensure_ascii=False).encode("utf-8"))
    return cache / (key + ".json")


def _retained_steps(authority, run):
    try:
        value = json.loads(_path(authority).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return ()
    return value["runs"].get(run, {}).get("steps", {}).values()


def _check_rows(authority, run):
    with C.database() as db:
        rows = db.execute(
            """SELECT data FROM operations WHERE thread=? AND json_extract(data,'$.operation')='check'
               AND json_extract(data,'$.source.runId')=? AND json_extract(data,'$.resourceId')=?
               ORDER BY seq DESC""",
            (authority["conversationId"], run, authority["resourceId"]),
        )
        return [json.loads(raw) for (raw,) in rows]


def _measured_outcome(operation):
    result = operation.get("result") or {}
    verified = result.get("verification") or {}
    execution = result.get("execution") or {}
    revision = operation.get("beforeRevision")
    outcome = verified.get("status")
    if (outcome in {"passed", "failed"} and operation["source"].get("actionId")
            and execution.get("executed") and not (execution.get("cancelled") or execution.get("timedOut"))
            and revision and revision == verified.get("revision") == execution.get("sourceRevision")):
        return outcome
    return None


def _witness(entry, operations):
    check = entry["check"]
    if not check:
        return None
    for operation in operations:
        source = operation["source"]
        if (entry["revision"] not in operation["target"].get("atlasWitnesses", ())
                or (source.get("logicalTaskId"), source.get("demandRevision")) != (entry["task"], entry["demand"])):
            continue
        cases = (operation["result"].get("diagnostics", {}).get("testReport") or {}).get("cases", ())
        outcomes = {row["state"] for row in cases if (row.get("framework"), row.get("selector")) ==
                    (check["framework"], check["selector"]) and row.get("state") in {"passed", "failed"}}
        if len(outcomes) == 1:
            return operation, next(iter(outcomes))
    return None


def _check_action(authority, run, operation, runtime, *, require_final_check=False):
    conversation = authority["conversationId"]
    action = evidence.detail(conversation, operation["source"]["actionId"], runtime, verify_owner=True)
    if action_review.graph(conversation, action, 0)["restricted"]:
        raise W.Problem("resource_denied", "原检查回执已不在当前读取范围。", 403)
    if require_final_check and action["state"] not in {"completed", "failed"}:
        # Background completion persists the operation before publishing the action.
        return None
    if (action["identityKind"] != "action" or action["runId"] != run
            or (require_final_check and action["tool"] != "run_project_check")
            or (action.get("impact") or {}).get("operationId") != operation["id"]):
        raise W.Problem("atlas_evidence_scope", "此动作与图谱保留的实测回执不一致。", 409)
    return action


def _receipt(step_id, title, outcome, operation, action, *, stale=False):
    return dict(stepId=step_id, title=title, status="stale" if stale else
                "verified" if outcome == "passed" else "failed", operationId=operation["id"],
                evidenceRef=action["id"], outcome=outcome)


def _witness_fingerprints(snapshot, sources, anchors):
    from atlas_core.engine import _CALL_EDGES

    # Recorded witnesses included a step's code anchors and their call and import dependencies.
    paths_by_symbol = {node["id"]: node["path"] for node in snapshot.nodes}
    dependency_kinds = _CALL_EDGES | {"import"}
    downstream = defaultdict(set)
    for edge in snapshot.edges:
        source, target = edge["source"], edge["target"]
        if edge["kind"] in dependency_kinds and source in paths_by_symbol and target in paths_by_symbol:
            downstream[source].add(target)

    seen = {anchor["symbolId"] for anchor in anchors}
    pending = list(seen)
    while pending:
        dependencies = downstream.get(pending.pop(), set()) - seen
        seen.update(dependencies)
        pending.extend(dependencies)
    dependency_paths = {paths_by_symbol[symbol] for symbol in seen if symbol in paths_by_symbol}
    # Historical witnesses hashed the stored bytes, including the original line endings.
    return {path: W.digest(sources[path]) for path in dependency_paths}


def _legacy_receipts(authority, run, operations, runtime):
    from . import native_atlas

    witnesses = [op for op in operations if op["target"].get("atlasWitnesses")]
    if not witnesses:
        return []
    measured = [(entry, match) for entry in _retained_steps(authority, run)
                if (match := _witness(entry, witnesses))]
    if not measured:
        return []

    snapshot, sources, coverage = native_atlas.retained_snapshot(authority, run)
    receipts = []
    for entry, (operation, outcome) in measured:
        action = _check_action(authority, run, operation, runtime)
        step = entry["step"]
        stale = (coverage == "explicit-targets"
                 or _witness_fingerprints(snapshot, sources, step["codeAnchors"]) != entry["fingerprints"])
        receipts.append(_receipt(step["id"], step["title"], outcome, operation, action, stale=stale))
    return receipts


def retained_receipts(authority, run):
    """Join the original run and selected checkout to each measured check."""
    operations = [(operation, outcome) for operation in _check_rows(authority, run)
                  if (outcome := _measured_outcome(operation))]
    if not operations:
        return []
    runtime = C.RuntimeView()
    receipts = _legacy_receipts(authority, run, [operation for operation, _ in operations], runtime)
    workspaces = W.registry()["workspaces"]
    for operation, outcome in operations:
        if operation["target"].get("atlasWitnesses"):
            continue
        workspace = workspaces.get(operation.get("workspaceId"))
        if not workspace or workspace["path"] != authority["path"]:
            continue
        try:
            action = _check_action(authority, run, operation, runtime, require_final_check=True)
        except W.Problem as error:
            if error.code != "evidence_missing":
                raise
            continue
        if action is None:
            continue
        title = operation["target"].get("checkLabel") or "检查命令"
        receipts.append(_receipt(operation["id"], title, outcome, operation, action,
                                 stale=operation["result"].get("matchesCurrentRevision") is False))
    return receipts
