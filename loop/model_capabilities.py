"""Interpret endpoint-declared model limits and controls for direct connections."""

from hashlib import sha256
import json
from urllib.parse import urlsplit

from .model_catalog import model_source

_EFFORTS = frozenset(("none", "minimal", "low", "medium", "high", "xhigh", "max", "ultra"))
_LIMIT_FIELDS = ("totalContextTokens", "maxInputTokens", "maxOutputTokens")
_DISCOVERY_FAMILIES = frozenset((
    "deepseek",
    "grok",
    "gemini",
    "mistral",
    "openrouter",
    "groq",
    "together",
    "fireworks",
    "siliconflow",
    "ollama",
    "lmstudio",
))


def family(base_url):
    source = model_source(base_url) or {}
    kind = source.get("id")
    if kind in _DISCOVERY_FAMILIES:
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


def _pick_int(mapping, *keys):
    if not isinstance(mapping, dict):
        return None
    for key in keys:
        value = mapping.get(key)
        if type(value) is int and 0 < value <= 2**53 - 1:
            return value
    return None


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
    if kind not in _DISCOVERY_FAMILIES or not isinstance(item, dict):
        return {}
    if kind == "deepseek":
        effort = item.get("effort")
        effort = effort if isinstance(effort, dict) else {}
        reasoning = _reasoning(effort.get("supported_levels"), effort.get("default_level"))
        if reasoning and "none" not in reasoning["reasoningEfforts"]:
            # DeepSeek Chat Completions supports a separate switch for disabling thinking.
            reasoning["reasoningEfforts"].insert(0, "none")
        context = item.get("context_window")
        max_input = item.get("max_input_tokens")
        max_output = item.get("max_output_tokens")
    elif kind == "grok":
        effort = item.get("capabilities")
        effort = effort if isinstance(effort, dict) else {}
        reasoning = _reasoning(effort.get("reasoning_effort"), effort.get("default_reasoning_effort"))
        context = _pick_int(item, "context_length", "context_window")
        max_input = _pick_int(item, "max_input_tokens", "max_prompt_length")
        max_output = _pick_int(item, "max_output_tokens", "max_completion_tokens")
    else:
        reasoning = {}
        top = item.get("top_provider") if isinstance(item.get("top_provider"), dict) else {}
        nested = item.get("limits") if isinstance(item.get("limits"), dict) else {}
        context = (
            _pick_int(item, "context_window", "context_length", "max_context_length",
                      "max_context_tokens", "max_model_len")
            or _pick_int(top, "context_length", "context_window")
            or _pick_int(nested, "context_window", "context_length", "context")
        )
        max_input = (
            _pick_int(item, "max_input_tokens", "inputTokenLimit", "input_token_limit", "max_prompt_tokens")
            or _pick_int(nested, "max_input_tokens", "input")
        )
        max_output = (
            _pick_int(item, "max_output_tokens", "max_completion_tokens", "outputTokenLimit", "output_token_limit")
            or _pick_int(top, "max_completion_tokens", "max_output_tokens")
            or _pick_int(nested, "max_output_tokens", "output")
        )
    limits = _limits(dict(totalContextTokens=context, maxInputTokens=max_input,
                          maxOutputTokens=max_output))
    return {"source": "endpoint", **limits, **reasoning} if limits or reasoning else {}


def find_model(items, model):
    rows = [row for row in items if isinstance(row, dict)]
    for row in rows:
        if row.get("id") == model:
            return row
    matches = [row for row in rows if isinstance(row.get("aliases"), list) and model in row["aliases"]]
    if len(matches) == 1:
        return matches[0]
    for row in rows:
        if row.get("name") == model:
            return row
    if isinstance(model, str) and model:
        alternate = model[7:] if model.startswith("models/") else "models/" + model
        prefixed = [row for row in rows if row.get("id") == alternate or row.get("name") == alternate]
        if len(prefixed) == 1:
            return prefixed[0]
    return {}


def selection(record):
    """Saved reasoning follows its endpoint, and a removed choice uses the endpoint default."""
    caps = public(record.get("capabilities"))
    value = record.get("reasoningEffort")
    result = {"capabilities": caps} if caps else {}
    if isinstance(value, str) and (not value or value in caps.get("reasoningEfforts", ())):
        result["reasoningEffort"] = value
    return result
