"""Project native Atlas reports and measured checks for one authorized L0 run."""

import json
from pathlib import Path
import re

from . import code_service as C, evidence, index, projects, workbench as W
from .evidence_redaction import redact
from .filelock import FileLock, atomic_json
from .tools import Tool, current_call


_REFERENCE = re.compile(r"[A-Za-z0-9_.:-]{1,160}")


def _path(authority):
    root = Path(authority["path"])
    cache = (index.db_path(root).parent / "atlas-observations").resolve()
    if cache.is_relative_to(root):
        raise W.Problem("atlas_cache_scope", "图谱记录目录必须在项目之外", 403)
    key = W.digest(json.dumps([authority["conversationId"], authority["resourceId"], str(root)],
                             ensure_ascii=False).encode("utf-8"))
    return cache / (key + ".json")


def _read(path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {"runs": {}, "latest": None}


def _records(state, run):
    return state["runs"].get(run, {"bindings": {}, "steps": {}})


def _text(value, field):
    if not isinstance(value, str) or not value.strip() or redact(value) != value:
        raise W.Problem("atlas_arguments", f"{field} 需要可记录的非空文本")
    return value


def _fields(value, required, optional=()):
    if not isinstance(value, dict) or not set(required) <= value.keys() or value.keys() - set(required) - set(optional):
        raise W.Problem("atlas_arguments", "图谱上报缺少必要字段或包含未经声明的字段")


def _binding(authority, root, run, value):
    _fields(value, ("id", "target", "meaning", "plannedLink", "evidenceRefs"))
    result = {key: _text(value[key], key) for key in ("id", "target", "meaning", "plannedLink")}
    references = value["evidenceRefs"]
    if not isinstance(references, list) or not references or any(
        not isinstance(aid, str) or not _REFERENCE.fullmatch(aid) for aid in references
    ) or len(set(references)) != len(references):
        raise W.Problem("atlas_arguments", "语义绑定需要原会话可查的动作证据编号")
    for aid in references:
        record = evidence.detail(authority["conversationId"], aid, C.RuntimeView(), verify_owner=True)
        if record.get("runId") != run:
            raise W.Problem("atlas_evidence_scope", "语义绑定的动作不属于本轮", 403)
        evidence.check_history_scope(authority["conversationId"], root, record)
    return dict(result, evidenceRefs=references, provenance="ai_report")


def _plan(value, snapshot, source):
    from atlas_core.behavior import _fingerprints
    from atlas_core.engine import anchor_for

    _fields(value, ("id", "title", "location", "symbols", "riskTags"), ("check",))
    result = {key: _text(value[key], key) for key in ("id", "title", "location")}
    symbols = value["symbols"]
    tags = value["riskTags"]
    if (not isinstance(symbols, list) or not symbols or
            any(not isinstance(symbol, str) for symbol in symbols) or len(set(symbols)) != len(symbols)
            or not isinstance(tags, list) or any(not isinstance(tag, str) for tag in tags)
            or len(set(tags)) != len(tags)):
        raise W.Problem("atlas_arguments", "请选择已测量的符号和有效的风险标签")
    nodes = {node["id"]: node for node in snapshot.nodes}
    if any(symbol not in nodes for symbol in symbols):
        raise W.Problem("atlas_symbol_unknown", "此版本未测量指定符号；请先核对当前检出目录和符号名", 409)
    anchors = [anchor_for(nodes[symbol], snapshot) for symbol in symbols]
    step = dict(result, codeAnchors=anchors, riskTags=[_text(tag, "riskTags") for tag in tags],
                status="planned", provenance="ai_report")
    check = value.get("check")
    if check is not None:
        _fields(check, ("framework", "selector"))
        check = {key: _text(check[key], key) for key in ("framework", "selector")}
    # Scope and fingerprints are held by the host. The model supplies symbol ids
    # and an expected test selector, but cannot supply a result or a witness.
    state = dict(step=step, check=check, fingerprints=_fingerprints(snapshot, anchors),
                 demand=source["demandRevision"], task=source["logicalTaskId"], action=source["actionId"])
    state["revision"] = W.digest(json.dumps(state, sort_keys=True, ensure_ascii=False).encode("utf-8"))
    return state


def record(session, root, resource_id, *, binding=None, step=None):
    from . import native_atlas, project_task_view
    from .working_context import atlas_basis

    task = atlas_basis(session, current_call() or {})
    if (binding is None) == (step is None):
        raise W.Problem("atlas_arguments", "每次上报一条语义绑定或一个业务步骤")
    thread, _, _, source = C.context_resource(root, resource_id, register_workspace=False)
    scope = projects.scope(thread["id"])
    authority = native_atlas.authority(thread["id"], resource_id, scope["revision"])
    run = source["runId"]
    if binding is not None:
        entry = _binding(authority, root, run, binding)
        kind, name = "bindings", entry["id"]
    else:
        view = project_task_view.lookup(thread["id"], resource_id)
        snapshot = native_atlas.current_snapshot(authority, project_view=view)
        entry = _plan(step, snapshot, source)
        kind, name = "steps", entry["step"]["id"]
    path = _path(authority)
    with FileLock(path.with_suffix(".lock")):
        native_atlas.authority(thread["id"], resource_id, scope["revision"])
        state = _read(path)
        records = state["runs"].setdefault(run, {"bindings": {}, "steps": {}})
        records[kind][name] = entry
        state["latest"] = run
        atomic_json(path, state)
    return {"ok": True, "kind": "binding" if binding is not None else "step", "id": name,
            "demandRevision": task["revision"], "provenance": "ai_report",
            "notice": "已记录来源和计划，运行结果由宿主检查回执确认。"}


def install(session, root, registry):
    properties = {
        "resource_id": {"type": "string"},
        "binding": {"type": "object", "description": "id、target、meaning、plannedLink、evidenceRefs（本轮真实动作编号）"},
        "step": {"type": "object", "description": "id、title、location、symbols（相对路径#符号）、riskTags，可选 check（framework 和精确测试 selector）"},
    }
    registry.add(Tool(
        "record_atlas_observation",
        "登记当前检出目录的语义绑定或业务步骤。源码编辑后按此版本的实测符号登记；"
        "check 关联即将执行的具名测试用例，宿主会检查来源和被测版本。该工具只写会话中的拟定观察。",
        {"type": "object", "properties": properties, "required": ["resource_id"], "additionalProperties": False},
        lambda resource_id, binding=None, step=None: record(session, root, resource_id, binding=binding, step=step),
        zone="offflow", kind="meta",
    ))


def _native_authority(conversation, resource, path):
    return {"conversationId": conversation, "resourceId": resource, "path": str(path)}


def check_witnesses(conversation, path, operation, view):
    """Record only plans whose files match the source actually about to run."""
    source = operation["source"]
    target = operation["target"]
    if (not source.get("nativeExecutor") or not source.get("runId")
            or target.get("purpose") != "acceptance" or target.get("writable_copy")
            or target.get("capture_changes") or target.get("include_conversation_record")):
        return []
    authority = _native_authority(conversation, operation["resourceId"], path)
    records = _records(_read(_path(authority)), source["runId"])
    if not records["steps"]:
        return []
    from .native_atlas import read_project_bytes

    observed = {}
    result = []
    for entry in records["steps"].values():
        if not entry["check"] or (entry["task"], entry["demand"]) != (
                source.get("logicalTaskId"), source.get("demandRevision")):
            continue
        for name in entry["fingerprints"]:
            if name in observed:
                continue
            try:
                raw = read_project_bytes(Path(path), name, project_view=view)
            except (OSError, ValueError, W.Problem):
                raw = None
            observed[name] = W.digest(raw) if raw is not None else None
        if all(observed[name] == digest for name, digest in entry["fingerprints"].items()):
            result.append(entry["revision"])
    return result


def _checks(authority, run):
    with C.database() as db:
        rows = db.execute(
            """SELECT data FROM operations WHERE thread=? AND json_extract(data,'$.operation')='check'
               AND json_extract(data,'$.source.runId')=? AND json_extract(data,'$.resourceId')=?
               AND json_array_length(data,'$.target.atlasWitnesses')>0 ORDER BY seq DESC""",
            (authority["conversationId"], run, authority["resourceId"]),
        )
        return [json.loads(raw) for (raw,) in rows]


def _receipt(entry, operations):
    check = entry["check"]
    if not check:
        return None
    for operation in operations:
        source = operation["source"]
        result = operation.get("result") or {}
        executed = result.get("execution") or {}
        verification = result.get("verification") or {}
        if (entry["revision"] not in operation["target"].get("atlasWitnesses", ())
                or (source.get("logicalTaskId"), source.get("demandRevision")) != (entry["task"], entry["demand"])
                or not source.get("actionId") or verification.get("status") not in {"passed", "failed"}
                or not executed.get("executed") or executed.get("cancelled") or executed.get("timedOut")
                or not operation.get("beforeRevision")
                or operation["beforeRevision"] != verification.get("revision")
                or operation["beforeRevision"] != executed.get("sourceRevision")):
            continue
        cases = (result.get("diagnostics", {}).get("testReport") or {}).get("cases", ())
        outcomes = {row["state"] for row in cases if (row.get("framework"), row.get("selector")) ==
                    (check["framework"], check["selector"]) and row.get("state") in {"passed", "failed"}}
        if len(outcomes) == 1:
            return {"id": operation["id"], "evidenceRef": source["actionId"], "outcome": next(iter(outcomes)),
                    "verifiedAnchors": entry["step"]["codeAnchors"], "provenance": "run_receipt"}
    return None


def project(authority, run, before, after, *, coverage):
    from atlas_core.behavior import _fingerprints, project_behavior

    state = _read(_path(authority))
    run = run or state["latest"]
    observations = _records(state, run)
    records = observations["steps"].values()
    operations = _checks(authority, run) if any(entry["check"] for entry in records) else []
    projected = []
    for entry in records:
        step = dict(entry["step"])
        if receipt := _receipt(entry, operations):
            current = _fingerprints(after, step["codeAnchors"])
            status = ("stale" if current != entry["fingerprints"] or coverage == "explicit-targets"
                      else "verified" if receipt["outcome"] == "passed" else "failed")
            step.update(status=status, receipt=receipt)
        projected.append(step)
    return project_behavior(before, after, run, {"bindings": list(observations["bindings"].values()),
                                                  "steps": projected, "deliverables": []})
