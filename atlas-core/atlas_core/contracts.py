"""Validate the shared Atlas JSON contracts without runtime dependencies."""

from functools import lru_cache
import json
from pathlib import Path
import re


ATLAS_SCHEMA_VERSION = "modot.atlas/1-draft"
_SCHEMA_ROOT = Path(__file__).with_name("schemas")
_KEYWORDS = {
    "$schema", "$id", "$defs", "$ref", "title", "description",
    "type", "const", "enum", "minimum", "minLength", "maxLength", "pattern",
    "properties", "required", "additionalProperties", "propertyNames",
    "items", "minItems", "uniqueItems", "oneOf",
}
_TYPES = {"object": dict, "array": list, "boolean": bool, "null": type(None), "string": str}


class ContractError(ValueError):
    """A contract violation with a JSON path to the invalid value."""


def validate_atlas(value):
    """Validate a snapshot and return that same value."""
    _validate(value, _schema("atlas.schema.json"))
    _check_spans(value, "$")
    return value


def validate_behavior_record(kind, record):
    """Check an independently written record against the shared Atlas schema."""
    schema = _schema("atlas.schema.json")
    _validate(record, schema["$defs"][kind], schema)
    _check_spans(record, "$")
    return record


def validate_boundary_config(value):
    """Validate shape before checking paths and relationships in a project."""
    _validate(value, _schema("boundaries.schema.json"))
    return value


@lru_cache(maxsize=2)
def _schema(filename):
    return json.loads((_SCHEMA_ROOT / filename).read_text(encoding="utf-8"))


def _child(path, name):
    if name.isidentifier():
        return f"{path}.{name}"
    return f"{path}[{json.dumps(name, ensure_ascii=False)}]"


def _same_literal(value, expected):
    # JSON distinguishes booleans from numbers even when Python does not.
    return isinstance(value, bool) == isinstance(expected, bool) and value == expected


def _is_type(value, kind):
    if kind == "integer":
        return type(value) is int or type(value) is float and value.is_integer()
    return type(value) is _TYPES[kind]


def _check_object(value, schema, root, path):
    properties = schema.get("properties", {})
    for name in schema.get("required", ()):
        if name not in value:
            raise ContractError(f"{_child(path, name)} is required")
    for name, item in value.items():
        if not isinstance(name, str):
            raise ContractError(f"{path} must use string property names")
        address = _child(path, name)
        if "propertyNames" in schema:
            _validate(name, schema["propertyNames"], root, address)
        if name in properties:
            _validate(item, properties[name], root, address)
        elif schema.get("additionalProperties", True) is False:
            raise ContractError(f"{address} is not a recognized property")
        elif "additionalProperties" in schema:
            _validate(item, schema["additionalProperties"], root, address)


def _check_array(value, schema, root, path):
    if len(value) < schema.get("minItems", 0):
        raise ContractError(f"{path} needs at least {schema['minItems']} item(s)")
    if "items" in schema:
        for i, item in enumerate(value):
            _validate(item, schema["items"], root, f"{path}[{i}]")
    if schema.get("uniqueItems") and len(set(value)) != len(value):
        # The bundled contract declares uniqueness only on arrays of strings.
        raise ContractError(f"{path} must not contain duplicate items")


def _check_string(value, schema, path):
    if len(value) < schema.get("minLength", 0) or len(value) > schema.get("maxLength", len(value)):
        raise ContractError(f"{path} has an invalid string length")
    if "pattern" in schema and not re.search(schema["pattern"], value):
        raise ContractError(f"{path} has an invalid format")


def _check_one_of(value, cases, root, path):
    matched = 0
    first_error = None
    for case in cases:
        try:
            _validate(value, case, root, path)
        except ContractError as error:
            if first_error is None:
                first_error = error
        else:
            matched += 1
    if matched != 1:
        raise ContractError(f"{path} does not match exactly one permitted shape") from first_error


def _validate(value, schema, root=None, path="$"):
    if isinstance(schema, bool):
        if not schema:
            raise ContractError(f"{path} is not permitted")
        return

    root = schema if root is None else root
    unsupported = schema.keys() - _KEYWORDS
    if unsupported:
        raise RuntimeError(f"Unsupported Atlas schema keywords: {unsupported}")
    if "$ref" in schema:
        reference = schema["$ref"]
        if not reference.startswith("#/$defs/"):
            raise RuntimeError("Atlas schema references must use local definitions")
        _validate(value, root["$defs"][reference.removeprefix("#/$defs/")], root, path)

    kind = schema.get("type")
    if kind:
        kinds = kind if isinstance(kind, list) else [kind]
        if not any(_is_type(value, allowed) for allowed in kinds):
            raise ContractError(f"{path} must be {' or '.join(kinds)}")
    if "const" in schema and not _same_literal(value, schema["const"]):
        raise ContractError(f"{path} must equal {schema['const']!r}")
    if "enum" in schema and not any(_same_literal(value, item) for item in schema["enum"]):
        choices = ", ".join(repr(item) for item in schema["enum"])
        raise ContractError(f"{path} must be one of {choices}")
    if "minimum" in schema and value < schema["minimum"]:
        raise ContractError(f"{path} must be at least {schema['minimum']}")

    if isinstance(value, dict):
        _check_object(value, schema, root, path)
    elif isinstance(value, list):
        _check_array(value, schema, root, path)
    elif isinstance(value, str):
        _check_string(value, schema, path)
    if "oneOf" in schema:
        _check_one_of(value, schema["oneOf"], root, path)


def _check_spans(value, path):
    if isinstance(value, dict):
        if "startLine" in value and value["endLine"] < value["startLine"]:
            raise ContractError(f"{_child(path, 'endLine')} must be at least startLine")
        for name, item in value.items():
            _check_spans(item, _child(path, name))
    elif isinstance(value, list):
        for i, item in enumerate(value):
            _check_spans(item, f"{path}[{i}]")
