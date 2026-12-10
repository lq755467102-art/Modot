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
_ABSENT = object()


class ContractError(ValueError):
    """A contract violation with a JSON path to the invalid value."""


def validate_atlas(value):
    """Validate a snapshot and return that same value."""
    check, _ = _schema("atlas.schema.json")
    return _with_spans(value, check)


def validate_behavior_record(kind, record):
    """Check an independently written record against the shared Atlas schema."""
    _, definitions = _schema("atlas.schema.json")
    return _with_spans(record, definitions[kind])


def validate_boundary_config(value):
    """Validate shape before checking paths and relationships in a project."""
    check, _ = _schema("boundaries.schema.json")
    check(value, [], None)
    return value


def _validate(value, schema, *, definitions=None, path="$"):
    """Validate one ad-hoc JSON Schema object (used by MCP protocol framing)."""
    defs = dict(definitions or {}, **schema.get("$defs", {}))

    @lru_cache(maxsize=None)
    def definition(name):
        return _compile(defs[name], definition)

    check = _compile(schema, definition)
    prefix = [part for part in path.removeprefix("$").lstrip(".").split(".") if part] if path != "$" else []
    check(value, prefix, None)
    return value


def _with_spans(value, check):
    spans = []
    check(value, [], spans)
    if spans:
        raise spans[0]
    return value


@lru_cache(maxsize=2)
def _schema(filename):
    raw = json.loads((_SCHEMA_ROOT / filename).read_text(encoding="utf-8"))
    definitions = raw.get("$defs", {})

    @lru_cache(maxsize=None)
    def definition(name):
        return _compile(definitions[name], definition)

    return _compile(raw, definition), {name: definition(name) for name in definitions}


def _address(path, last=_ABSENT):
    names = path if last is _ABSENT else (*path, last)
    pieces = ["$"]
    for name in names:
        if isinstance(name, int):
            pieces.append(f"[{name}]")
        elif name.isidentifier():
            pieces.append(f".{name}")
        else:
            pieces.append(f"[{json.dumps(name, ensure_ascii=False)}]")
    return "".join(pieces)


def _same_literal(value, expected):
    # JSON distinguishes booleans from numbers even when Python does not.
    return isinstance(value, bool) == isinstance(expected, bool) and value == expected


def _remember_span(value, path, spans):
    # Span diagnostics used to follow all schema validation, in document order.
    # Keep that precedence while recording the first problem during the walk.
    try:
        if value["endLine"] < value["startLine"]:
            spans.append(ContractError(f"{_address(path, 'endLine')} must be at least startLine"))
    except (KeyError, TypeError) as error:
        spans.append(error)


def _unchecked(value, path, spans):
    """Keep span checks even below a schema that permits arbitrary values."""
    if spans is None or spans:
        return
    if isinstance(value, dict):
        if "startLine" in value:
            _remember_span(value, path, spans)
        for name, item in value.items():
            path.append(name)
            try:
                _unchecked(item, path, spans)
            finally:
                path.pop()
    elif isinstance(value, list):
        for i, item in enumerate(value):
            path.append(i)
            try:
                _unchecked(item, path, spans)
            finally:
                path.pop()


def _forbidden(value, path, spans):
    raise ContractError(f"{_address(path)} is not permitted")


def _object_check(value, path, spans, properties, required, property_names, additional):
    for name in required:
        if name not in value:
            raise ContractError(f"{_address(path, name)} is required")
    if spans is not None and not spans and "startLine" in value:
        _remember_span(value, path, spans)
    for name, item in value.items():
        if not isinstance(name, str):
            raise ContractError(f"{_address(path)} must use string property names")
        child = properties.get(name, additional)
        path.append(name)
        try:
            if property_names is not None:
                property_names(name, path, None)
            if child is False:
                raise ContractError(f"{_address(path)} is not a recognized property")
            child(item, path, spans)
        finally:
            path.pop()


def _one_of(value, path, cases):
    matched = 0
    first_error = None
    for case in cases:
        try:
            # Alternatives constrain an already visited value. A losing case
            # must not report a span ahead of the primary structure.
            case(value, path, None)
        except ContractError as error:
            if first_error is None:
                first_error = error
        else:
            matched += 1
    if matched != 1:
        raise ContractError(f"{_address(path)} does not match exactly one permitted shape") from first_error


def _compile(schema, definition):
    if schema is True:
        return _unchecked
    if schema is False:
        return _forbidden
    unsupported = schema.keys() - _KEYWORDS
    if unsupported:
        raise RuntimeError(f"Unsupported Atlas schema keywords: {unsupported}")

    reference = None
    if "$ref" in schema:
        pointer = schema["$ref"]
        if not pointer.startswith("#/$defs/"):
            raise RuntimeError("Atlas schema references must use local definitions")
        reference = definition(pointer.removeprefix("#/$defs/"))
        if len(schema) == 1:
            return reference

    kinds = schema.get("type", ())
    kinds = (kinds,) if isinstance(kinds, str) else tuple(kinds)
    types = tuple(_TYPES[kind] for kind in kinds if kind != "integer")
    integer = "integer" in kinds
    type_message = " or ".join(kinds)
    constant = schema.get("const", _ABSENT)
    choices = schema.get("enum")
    strings = frozenset(choices) if choices is not None and all(type(item) is str for item in choices) else None
    choices_message = ", ".join(map(repr, choices)) if choices is not None else None
    minimum = schema.get("minimum")
    min_length = schema.get("minLength", 0)
    max_length = schema.get("maxLength")
    search = re.compile(schema["pattern"]).search if "pattern" in schema else None
    properties = {name: _compile(child, definition) for name, child in schema.get("properties", {}).items()}
    required = tuple(schema.get("required", ()))
    property_names = _compile(schema["propertyNames"], definition) if "propertyNames" in schema else None
    additional = schema.get("additionalProperties", True)
    additional = False if additional is False else _compile(additional, definition)
    items = _compile(schema.get("items", True), definition)
    min_items = schema.get("minItems", 0)
    unique = schema.get("uniqueItems", False)
    cases = tuple(_compile(case, definition) for case in schema.get("oneOf", ()))

    def check(value, path, spans):
        if reference is not None:
            reference(value, path, spans)
            spans = None  # The reference has already visited the full value.

        actual = type(value)
        if kinds and actual not in types and not (integer and (
            actual is int or actual is float and value.is_integer()
        )):
            raise ContractError(f"{_address(path)} must be {type_message}")
        if constant is not _ABSENT and not _same_literal(value, constant):
            raise ContractError(f"{_address(path)} must equal {constant!r}")
        if choices is not None:
            match = value in strings if strings is not None and actual is str else any(
                _same_literal(value, item) for item in choices
            )
            if not match:
                raise ContractError(f"{_address(path)} must be one of {choices_message}")
        if minimum is not None and value < minimum:
            raise ContractError(f"{_address(path)} must be at least {minimum}")

        if actual is str or (not kinds and isinstance(value, str)):
            length = len(value)
            if length < min_length or max_length is not None and length > max_length:
                raise ContractError(f"{_address(path)} has an invalid string length")
            if search is not None and not search(value):
                raise ContractError(f"{_address(path)} has an invalid format")
        elif actual is dict or isinstance(value, dict):
            _object_check(value, path, spans, properties, required, property_names, additional)
        elif actual is list or isinstance(value, list):
            if len(value) < min_items:
                raise ContractError(f"{_address(path)} needs at least {min_items} item(s)")
            if items is not _unchecked or spans is not None and not spans:
                for i, item in enumerate(value):
                    path.append(i)
                    try:
                        items(item, path, spans)
                    finally:
                        path.pop()
            if unique and len(set(value)) != len(value):
                # The bundled contract declares uniqueness only on arrays of strings.
                raise ContractError(f"{_address(path)} must not contain duplicate items")

        if cases:
            _one_of(value, path, cases)

    return check
