"""Closed, bounded offline schema profile for application-approved MCP tools."""

from hashlib import sha256

from jsonschema import Draft202012Validator, SchemaError
from pydantic import JsonValue

from aegis.core.errors import InvalidInputError
from aegis.core.json import canonical_json
from aegis.core.mcp import MCPToolBinding, MCPToolDescriptor, MCPToolPin

_FORBIDDEN = {
    "$ref",
    "$id",
    "$anchor",
    "$dynamicRef",
    "$dynamicAnchor",
    "$recursiveRef",
    "$recursiveAnchor",
    "format",
    "$vocabulary",
}
_MAPS = {"properties", "patternProperties", "$defs", "dependentSchemas"}
_ARRAYS = {"allOf", "anyOf", "oneOf", "prefixItems"}
_SINGLE = {
    "items",
    "contains",
    "additionalProperties",
    "unevaluatedProperties",
    "propertyNames",
    "not",
    "if",
    "then",
    "else",
    "unevaluatedItems",
    "additionalItems",
    "contentSchema",
}
RESERVED_ARGUMENTS = {"tenant_id", "user_id", "principal", "roles", "scopes", "policy_version"}


def descriptor_hash(descriptor: MCPToolDescriptor) -> str:
    return sha256(canonical_json(descriptor.model_dump(mode="json")).encode("utf-8")).hexdigest()


def tool_pin(binding: MCPToolBinding) -> MCPToolPin:
    return MCPToolPin(
        server_id=binding.server_id,
        server_version=binding.server_version,
        tool_name=binding.descriptor.name,
        tool_version=binding.descriptor.version,
        descriptor_hash=descriptor_hash(binding.descriptor),
    )


def _check_nodes(node: object, *, root: bool = False) -> None:
    if isinstance(node, bool):
        return
    if not isinstance(node, dict):
        raise InvalidInputError()
    if _FORBIDDEN.intersection(node) or ("$schema" in node and not root):
        raise InvalidInputError()
    if "$schema" in node and node["$schema"] != "https://json-schema.org/draft/2020-12/schema":
        raise InvalidInputError()
    for key, value in node.items():
        if key in _MAPS and isinstance(value, dict):
            for child in value.values():
                _check_nodes(child)
        elif key in _ARRAYS and isinstance(value, list):
            for child in value:
                _check_nodes(child)
        elif key in _SINGLE:
            _check_nodes(value)


def checked_schema(schema: dict[str, JsonValue], max_chars: int) -> Draft202012Validator:
    """No reference retrieval, custom formats, or dialect switching."""
    try:
        if len(canonical_json(schema)) > max_chars:
            raise InvalidInputError()
        if schema.get("type") != "object" or schema.get("additionalProperties") is not False:
            raise InvalidInputError()
        _check_nodes(schema, root=True)
        Draft202012Validator.check_schema(schema)
        return Draft202012Validator(schema)
    except (SchemaError, ValueError, TypeError, RecursionError):
        raise InvalidInputError() from None


def check_binding(binding: MCPToolBinding, max_chars: int) -> None:
    if not binding.descriptor.read_only:
        raise InvalidInputError()
    checked_schema(binding.descriptor.input_schema, max_chars)
    checked_schema(binding.descriptor.output_schema, max_chars)
    schema = binding.descriptor.input_schema
    properties = schema.get("properties")
    required = schema.get("required")
    if (
        not isinstance(properties, dict)
        or RESERVED_ARGUMENTS.intersection(properties)
        or not isinstance(required, list)
        or "snapshot_id" not in required
        or "snapshot_id" not in properties
    ):
        raise InvalidInputError()
