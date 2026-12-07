"""JSON-RPC and stdio transport for the Atlas MCP adapter."""

from copy import deepcopy
from importlib.resources import files
import json
import sys

from atlas_core.contracts import ContractError, _validate, validate_behavior_record


PROTOCOL_VERSION = "2025-06-18"
COMPATIBLE_VERSIONS = frozenset({PROTOCOL_VERSION, "2024-11-05"})
_TEXT = {"type": "string", "minLength": 1}
_META = {"type": "object"}


def _object(required, optional=None, *, definitions=None):
    schema = {
        "type": "object",
        "properties": {**required, **(optional or {})},
        "required": list(required),
        "additionalProperties": False,
    }
    if definitions is not None:
        schema["$defs"] = definitions
    return schema


def _reported_input(schema, *owned_fields):
    schema = deepcopy(schema)
    for field in owned_fields:
        schema["properties"].pop(field)
    schema["required"] = [field for field in schema["required"] if field not in owned_fields]
    schema.pop("oneOf", None)
    return schema


def _tool_definitions():
    resource = files("atlas_core").joinpath("schemas", "atlas.schema.json")
    atlas = json.loads(resource.read_text(encoding="utf-8"))["$defs"]
    binding = _reported_input(atlas["binding"], "provenance")
    planned = _reported_input(atlas["step"], "provenance", "status", "receipt")
    run = {"runId": _TEXT}
    project_path = {"$ref": "#/$defs/projectPath"}
    return {
        "atlas_scan_delta": (
            "Scan a run against its baseline and return measured code structure, changes, and impact.",
            _object(
                run,
                {
                    "baseRevision": _TEXT,
                    "changedPaths": {"type": "array", "items": project_path, "uniqueItems": True},
                },
                definitions={"projectPath": atlas["projectPath"]},
            ),
        ),
        "atlas_record_binding": (
            "Record an AI interpretation of an observed target and its supporting evidence references.",
            _object({**run, "binding": binding}),
        ),
        "atlas_record_behavior": (
            "Record a planned business step and its code positions for later verification.",
            _object({**run, "step": planned},
                    definitions={key: atlas[key] for key in ("anchor", "projectPath", "sha256")}),
        ),
        "atlas_attach_receipt": (
            "Attach a host-verified run receipt by its evidence reference to an existing step.",
            _object({**run, "evidenceRef": _TEXT, "stepId": _TEXT}),
        ),
        "atlas_check_consistency": (
            "Check the current measured graph, architecture rules, and recorded step status.",
            _object(run),
        ),
        "atlas_open_view": (
            "Return the authenticated local read-only Atlas viewer URL for this run.",
            _object(run),
        ),
    }


_TOOLS = _tool_definitions()
_INITIALIZE = _object({"protocolVersion": _TEXT, "capabilities": _META, "clientInfo": _META}, {"_meta": _META})
_TOOL_CALL = _object({"name": _TEXT}, {"arguments": {"type": "object"}, "_meta": _META})
_TOOL_LIST = _object({}, {"cursor": _TEXT, "_meta": _META})
_PING = _object({}, {"_meta": _META})


def _format_json(value):
    return json.dumps(value, ensure_ascii=True, allow_nan=False, separators=(",", ":"))


def _error(request_id, code, message):
    return {"jsonrpc": "2.0", "id": request_id, "error": {"code": code, "message": message}}


def _reply(request_id, result):
    return {"jsonrpc": "2.0", "id": request_id, "result": result}


def _content(text):
    return [{"type": "text", "text": text}]


class Protocol:
    """Validate MCP requests and forward only admitted tool calls to the host service."""

    def __init__(self, service):
        self.service = service

    def dispatch(self, request):
        if (
            not isinstance(request, dict) or request.get("jsonrpc") != "2.0"
            or not isinstance(request.get("method"), str) or not request["method"]
        ):
            return _error(None, -32600, "Invalid JSON-RPC request.")
        if "id" not in request:
            # This adapter sends no requests of its own. Notifications carry no tool authority.
            return None
        request_id = request["id"]
        if type(request_id) not in (int, str):
            return _error(None, -32600, "A request id must be a string or integer.")
        method = request["method"]
        params = request.get("params", {})
        try:
            if method == "initialize":
                _validate(params, _INITIALIZE)
                version = params["protocolVersion"]
                return _reply(request_id, {
                    "protocolVersion": version if version in COMPATIBLE_VERSIONS else PROTOCOL_VERSION,
                    "capabilities": {"tools": {"listChanged": False}},
                    "serverInfo": {"name": "modot-project-atlas", "version": "0.1.0"},
                })
            if method == "ping":
                _validate(params, _PING)
                return _reply(request_id, {})
            if method == "tools/list":
                _validate(params, _TOOL_LIST)
                if "cursor" in params:
                    raise ContractError("The Atlas tool list has no additional page.")
                return _reply(request_id, {"tools": [
                    {"name": name, "description": description, "inputSchema": deepcopy(schema)}
                    for name, (description, schema) in _TOOLS.items()
                ]})
            if method == "tools/call":
                return self._call(request_id, params)
            return _error(request_id, -32601, "Method not found.")
        except ContractError as error:
            return _error(request_id, -32602, str(error))
        except Exception:
            return _error(request_id, -32603, "Atlas could not complete the request.")

    def _call(self, request_id, params):
        _validate(params, _TOOL_CALL)
        name = params["name"]
        if name not in _TOOLS:
            raise ContractError("Unknown Atlas tool name.")
        arguments = params.get("arguments", {})
        _validate(arguments, _TOOLS[name][1], path="$.arguments")
        if "binding" in arguments:
            validate_behavior_record("binding", dict(arguments["binding"], provenance="ai_report"))
        if "step" in arguments:
            validate_behavior_record("step", dict(arguments["step"], provenance="ai_report", status="planned"))
        try:
            result = self.service.call(name, arguments)
        except ValueError as error:
            return _reply(request_id, {"content": _content(str(error)), "isError": True})
        if not isinstance(result, dict):
            raise TypeError("An Atlas tool result must be a JSON object.")
        return _reply(request_id, {
            "content": _content(_format_json(result)),
            "structuredContent": result,
            "isError": False,
        })


def _unique_fields(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate JSON field.")
        result[key] = value
    return result


def _invalid_number(_value):
    raise ValueError("Invalid JSON number.")


def decode_request(message: bytes):
    """Decode one UTF-8 JSON frame with duplicate keys and non-JSON numbers rejected."""
    return json.loads(message.decode("utf-8"), object_pairs_hook=_unique_fields,
                      parse_constant=_invalid_number)


def serve_stdio(protocol, stdin=None, stdout=None):
    """Serve one MCP message per line on binary standard streams."""
    stdin = sys.stdin.buffer if stdin is None else stdin
    stdout = sys.stdout.buffer if stdout is None else stdout
    for line in stdin:
        try:
            result = protocol.dispatch(decode_request(line))
        except (ValueError, RecursionError):
            result = _error(None, -32700, "Invalid UTF-8 JSON message.")
        if result is not None:
            stdout.write((_format_json(result) + "\n").encode("utf-8"))
            stdout.flush()
