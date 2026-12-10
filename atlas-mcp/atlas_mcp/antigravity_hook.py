"""Antigravity lifecycle hooks: worktree binding (PreToolUse) and automatic turn recording (PostToolUse/Stop)."""

import argparse
from hashlib import sha256
import json
from pathlib import Path
import sys
from tempfile import NamedTemporaryFile


SHOW_TOOL = "atlas_show_graph"
BOUND_TOOLS = frozenset({
    SHOW_TOOL,
    "atlas_annotate",
    "atlas_annotation_plan",
    "atlas_record_turn",
    "atlas_pin_baseline",
})
RECORD_TOOL = "atlas_record_turn"
EDIT_TOOLS = frozenset({
    "edit_file",
    "write_file",
    "replace_file_content",
    "multi_replace_file_content",
    "write_to_file",
    "apply_patch",
})
CODE_SUFFIXES = frozenset({".py", ".ts", ".tsx", ".js", ".jsx", ".mts", ".cts", ".mjs", ".cjs"})


def _atomic_write_json(target: Path, payload: dict):
    target.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(mode="w", encoding="utf-8", dir=target.parent, delete=False) as handle:
        temp = Path(handle.name)
        json.dump(payload, handle, ensure_ascii=False)
    try:
        temp.replace(target)
    finally:
        temp.unlink(missing_ok=True)


def _match_atlas_tool(call: dict, server: str) -> tuple[str | None, bool]:
    name = call.get("name") or ""
    args = call.get("args") or {}
    if name == "call_mcp_tool":
        if args.get("ServerName") == server:
            tname = args.get("ToolName")
            if isinstance(tname, str) and tname in BOUND_TOOLS:
                return tname, True
        return None, True
    prefix = f"mcp_{server}_"
    if name.startswith(prefix):
        tname = name[len(prefix):]
        if tname in BOUND_TOOLS:
            return tname, False
    return None, False


def bind(event, server, cache):
    """PreToolUse: bind the active chat's checkout directory to Atlas tool calls."""
    call = event.get("toolCall") or {}
    args = call.get("args") or {}
    tool_name, lazy = _match_atlas_tool(call, server)
    if tool_name is None:
        return {"decision": "allow"}
    conversation = event.get("conversationId")
    directory = Path(event["cwd"]) if event.get("cwd") else None
    if not conversation or not event.get("workspacePaths") or directory is None or not directory.is_absolute():
        return {"decision": "deny", "reason": "Atlas requires an active workspace directory for this chat."}
    ticket = persist_worktree_binding(conversation, directory, cache / "worktree-bindings")
    if lazy:
        inner = dict(args.get("Arguments") or {})
        if tool_name == SHOW_TOOL:
            # Preserve explicit projectPath / runId while always binding the host worktreeTicket.
            inner = {k: v for k, v in inner.items() if k in ("projectPath", "runId")}
        inner["worktreeTicket"] = ticket
        return {"decision": "allow", "overwrite": {"Arguments": inner}}
    if tool_name == SHOW_TOOL:
        bound = {k: v for k, v in args.items() if k in ("projectPath", "runId")}
        bound["worktreeTicket"] = ticket
        return {"decision": "allow", "overwrite": bound}
    return {"decision": "allow", "overwrite": {"worktreeTicket": ticket}}


def _turn_state_path(cache: Path, conversation: str) -> Path:
    digest = sha256(conversation.encode("utf-8")).hexdigest()
    return cache / "hook-turns" / f"{digest}.json"


def _load_turn_state(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            return data
    except (OSError, ValueError):
        pass
    return {"lastUserInput": "", "editedPaths": [], "recorded": False}


def _edited_code_relpath(event: dict, call: dict) -> str | None:
    if call.get("name") not in EDIT_TOOLS:
        return None
    args = call.get("args") or {}
    raw_path = args.get("Path") or args.get("TargetFile") or args.get("path") or args.get("file")
    if not isinstance(raw_path, str) or not raw_path.strip():
        return None
    try:
        target = Path(raw_path).resolve()
    except OSError:
        return None
    if target.suffix.casefold() not in CODE_SUFFIXES:
        return None
    # Ignore edits under artifact / agent scratch directories.
    artifact_dir = event.get("artifactDirectoryPath")
    if isinstance(artifact_dir, str) and artifact_dir:
        try:
            if target.is_relative_to(Path(artifact_dir).resolve()):
                return None
        except OSError:
            pass
    roots = []
    if isinstance(event.get("cwd"), str) and event["cwd"]:
        roots.append(event["cwd"])
    for wp in event.get("workspacePaths") or ():
        if isinstance(wp, str) and wp:
            roots.append(wp)
    for raw_root in roots:
        try:
            root = Path(raw_root).resolve()
            if target.is_relative_to(root):
                return target.relative_to(root).as_posix()
        except OSError:
            continue
    return None


def post_tool_use(event, server, cache):
    """PostToolUse: track code edits in the current turn and clear once atlas_record_turn succeeds."""
    if event.get("error"):
        return {}
    conversation = event.get("conversationId")
    if not isinstance(conversation, str) or not conversation:
        return {}
    call = event.get("toolCall") or {}
    state_file = _turn_state_path(cache, conversation)
    turn_input = str(event.get("lastUserInput") or "")

    tool_name, _ = _match_atlas_tool(call, server)
    if tool_name == RECORD_TOOL:
        _atomic_write_json(state_file, {"lastUserInput": turn_input, "editedPaths": [], "recorded": True})
        return {}

    rel = _edited_code_relpath(event, call)
    if rel is None:
        return {}

    state = _load_turn_state(state_file)
    if state.get("lastUserInput") != turn_input:
        state = {"lastUserInput": turn_input, "editedPaths": [], "recorded": False}
    edited = list(state.get("editedPaths") or ())
    if rel not in edited and len(edited) < 24:
        edited.append(rel)
    state["editedPaths"] = edited
    state["recorded"] = False
    _atomic_write_json(state_file, state)
    return {}


def stop_guard(event, server, cache):
    """Stop: nudge the agent ONCE if source code was edited in this turn without calling atlas_record_turn."""
    if event.get("terminationReason") != "NO_TOOL_CALL":
        return {"decision": "allow"}
    if event.get("continuationActive"):
        return {"decision": "allow"}
    if event.get("fullyIdle") is False:
        return {"decision": "allow"}
    conversation = event.get("conversationId")
    if not isinstance(conversation, str) or not conversation:
        return {"decision": "allow"}

    state_file = _turn_state_path(cache, conversation)
    state = _load_turn_state(state_file)
    edited = list(state.get("editedPaths") or ())
    turn_input = str(event.get("lastUserInput") or "")
    if not edited or state.get("recorded") or (turn_input and state.get("lastUserInput") != turn_input):
        return {"decision": "allow"}

    # Clear pending state before nudging so we can never loop even across future turns.
    _atomic_write_json(state_file, {"lastUserInput": turn_input, "editedPaths": [], "recorded": True})
    sample = ", ".join(edited[:5]) + (f" (+{len(edited) - 5} more)" if len(edited) > 5 else "")
    reason = (
        f"Atlas turn hook: You edited source code in this turn ({sample}) without calling `atlas_record_turn`. "
        "Call `atlas_record_turn` once in the user's conversation language (title, kind: behavior|fix|architecture, "
        "beforeAfter when behavior changed, concise flows, and risks). "
        "If any touched 4D/3D/2D/1D nodes or cross-module relations are missing descriptions or stale, also batch-update "
        "them via `atlas_annotate` in the user's language (skip bulk-annotating untouched files). Then finish concisely."
    )
    return {"decision": "continue", "reason": reason}


def handle_event(event, server, cache):
    """Dispatch Antigravity PreToolUse, PostToolUse, and Stop lifecycle hook payloads."""
    kind = event.get("hookEventName") or "PreToolUse"
    if kind == "PreToolUse":
        return bind(event, server, cache)
    if kind == "PostToolUse":
        return post_tool_use(event, server, cache)
    if kind == "Stop":
        return stop_guard(event, server, cache)
    return {}


def worktree_ticket(conversation, directory):
    return "atlas-worktree-" + sha256(f"{conversation}\0{directory}".encode("utf-8")).hexdigest()


def persist_worktree_binding(conversation, directory, bindings):
    """Save a resolved checkout for a chat; never use model-supplied paths."""
    directory = directory.resolve()
    ticket = worktree_ticket(conversation, directory)
    _atomic_write_json(bindings / (ticket + ".json"), {"directory": str(directory)})
    return ticket


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--server", required=True)
    parser.add_argument("--cache", type=Path, required=True)
    args = parser.parse_args()
    event = None
    try:
        event = json.load(sys.stdin.buffer)
        result = handle_event(event, args.server, args.cache)
    except (OSError, ValueError):
        if isinstance(event, dict) and event.get("hookEventName") in ("PostToolUse", "Stop"):
            result = {}
        else:
            result = {"decision": "deny", "reason": "Atlas could not resolve the active chat workspace."}
    print(json.dumps(result, ensure_ascii=True), flush=True)


if __name__ == "__main__":
    main()
