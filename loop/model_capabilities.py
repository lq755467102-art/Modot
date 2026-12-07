"""Interpret endpoint-declared model limits and controls for direct connections."""

from hashlib import sha256
import json
from urllib.parse import urlsplit

from .model_catalog import model_source

_EFFORTS = frozenset(("none", "minimal", "low", "medium", "high", "xhigh", "max", "ultra"))
_LIMIT_FIELDS = ("totalContextTokens", "maxInputTokens", "maxOutputTokens")


def family(base_url):
    source = model_source(base_url) or {}
    kind = source.get("id")
    if kind in ("deepseek", "grok"):
        return kind
    # The documented regional xAI endpoint has its own model availability.
    try:
        url = urlsplit(base_url)
        if (url.scheme == "https" and url.hostname == "us.api.x.ai" and url.port in (None, 443)
                and url.path.rstrip("/") == "/v1" and not
                (url.username or url.password or url.query or url.fragment)):
            return "grok"
    except (TypeError, ValueError):
        pass
    return ""


def binding(route):
    """Local identity. Its inputs and hash do not leave the backend."""
    parts = [route.get("base_url", "").rstrip("/"), route.get("model", ""), route.get("api_key", "")]
    return sha256(json.dumps(parts, ensure_ascii=False).encode("utf-8")).hexdigest()


def _limits(values):
    return {name: value for name, value in values.items()
            if type(value) is int and 0 < value <= 2**53 - 1}


def _reasoning(values, default):
    if not isinstance(values, list):
        return {}
    choices = list(dict.fromkeys(value for value in values
                                 if isinstance(value, str) and value in _EFFORTS))
    if not choices:
        return {}
    result = {"reasoningEfforts": choices}
    if default in choices:
        result["defaultReasoningEffort"] = default
    return result


def public(value):
    """Allow only recognized metadata fields, even when loading a local profile."""
    if not isinstance(value, dict) or value.get("source") != "endpoint":
        return {}
    caps = _limits({name: value.get(name) for name in _LIMIT_FIELDS})
    caps.update(_reasoning(value.get("reasoningEfforts"), value.get("defaultReasoningEffort")))
    return {"source": "endpoint", **caps} if caps else {}


def from_model(kind, item):
    """Each total, input and output limit retains its endpoint-defined semantics."""
    if kind not in ("deepseek", "grok") or not isinstance(item, dict):
        return {}
    if kind == "deepseek":
        effort = item.get("effort")
        effort = effort if isinstance(effort, dict) else {}
        reasoning = _reasoning(effort.get("supported_levels"), effort.get("default_level"))
        if reasoning and "none" not in reasoning["reasoningEfforts"]:
            # DeepSeek Chat Completions supports a separate switch for disabling thinking.
            reasoning["reasoningEfforts"].insert(0, "none")
        context = item.get("context_window")
    else:
        effort = item.get("capabilities")
        effort = effort if isinstance(effort, dict) else {}
        reasoning = _reasoning(effort.get("reasoning_effort"), effort.get("default_reasoning_effort"))
        context = item.get("context_length")
    limits = _limits(dict(totalContextTokens=context, maxInputTokens=item.get("max_input_tokens"),
                          maxOutputTokens=item.get("max_output_tokens")))
    return {"source": "endpoint", **limits, **reasoning} if limits or reasoning else {}


def find_model(items, model):
    rows = [row for row in items if isinstance(row, dict)]
    for row in rows:
        if row.get("id") == model:
            return row
    matches = [row for row in rows if isinstance(row.get("aliases"), list) and model in row["aliases"]]
    return matches[0] if len(matches) == 1 else {}


def selection(record):
    """Saved reasoning follows its endpoint, and a removed choice uses the endpoint default."""
    caps = public(record.get("capabilities"))
    value = record.get("reasoningEffort")
    result = {"capabilities": caps} if caps else {}
    if isinstance(value, str) and (not value or value in caps.get("reasoningEfforts", ())):
        result["reasoningEffort"] = value
    return result
