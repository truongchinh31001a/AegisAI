"""Offline Draft 2020-12 validation for trusted application-owned schemas."""

from collections.abc import Iterator
from urllib.parse import unquote

from jsonschema import Draft202012Validator
from pydantic import JsonValue

_DIALECT = "https://json-schema.org/draft/2020-12/schema"
_MAPS = ("$defs", "properties", "patternProperties", "dependentSchemas")
_LISTS = ("allOf", "anyOf", "oneOf", "prefixItems")
_SINGLES = (
    "additionalProperties",
    "unevaluatedProperties",
    "propertyNames",
    "contains",
    "not",
    "if",
    "then",
    "else",
    "items",
    "unevaluatedItems",
    "contentSchema",
)
_UNSUPPORTED = {"$id", "$anchor", "$dynamicRef", "$dynamicAnchor", "$recursiveRef", "format"}


def _children(schema: dict[str, JsonValue]) -> Iterator[JsonValue]:
    for keyword in _MAPS:
        value = schema.get(keyword)
        if isinstance(value, dict):
            yield from value.values()
    for keyword in _LISTS:
        value = schema.get(keyword)
        if isinstance(value, list):
            yield from value
    for keyword in _SINGLES:
        if keyword in schema:
            yield schema[keyword]


def _resolve(schema: dict[str, JsonValue], reference: JsonValue) -> JsonValue:
    if not isinstance(reference, str) or (reference != "#" and not reference.startswith("#/")):
        raise ValueError("Only local JSON Pointer references are supported")
    value: JsonValue = schema
    if reference != "#":
        for part in unquote(reference[2:]).split("/"):
            key = part.replace("~1", "/").replace("~0", "~")
            if isinstance(value, dict):
                value = value[key]
            elif isinstance(value, list) and key.isdecimal():
                value = value[int(key)]
            else:
                raise ValueError("Unresolved schema reference")
    return value


def checked_validator(schema: dict[str, JsonValue]) -> Draft202012Validator:
    """Forbid retrieval, dialect switching and silently unenforced format assertions.

    JSON Schema is validated by the jsonschema package, not by this walker.
    The walker only restricts supported reference/dialect features before evaluation.
    """
    if schema.get("type") != "object":
        raise ValueError("Prompt schemas must declare object roots")
    if schema.get("additionalProperties") is not False:
        raise ValueError("Prompt schema roots must explicitly reject undeclared fields")
    pending: list[JsonValue] = [schema]
    seen: set[int] = set()
    while pending:
        current = pending.pop()
        if isinstance(current, bool):
            continue
        if not isinstance(current, dict):
            raise ValueError("Invalid subschema")
        if id(current) in seen:
            continue
        seen.add(id(current))
        if _UNSUPPORTED.intersection(current):
            raise ValueError("Unsupported schema feature")
        if "$schema" in current and current["$schema"] not in {_DIALECT, _DIALECT + "#"}:
            raise ValueError("Unsupported schema dialect")
        Draft202012Validator.check_schema(current)
        if "$ref" in current:
            pending.append(_resolve(schema, current["$ref"]))
        pending.extend(_children(current))
    return Draft202012Validator(schema)
