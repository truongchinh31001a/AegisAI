"""Strict internal MCP metadata and inline result envelopes."""

import pytest
from pydantic import ValidationError

from aegis.core.contracts import ToolStatus
from aegis.core.errors import ErrorCode
from aegis.core.mcp import MCPCatalog, MCPLimits, MCPReply, MCPToolDescriptor, MCPToolResult


def descriptor() -> MCPToolDescriptor:
    return MCPToolDescriptor(
        name="metadata",
        version="v1",
        description="Private description",
        read_only=True,
        input_schema={"type": "object"},
        output_schema={"type": "object"},
    )


def reply_payload() -> dict[str, object]:
    return {
        "pin": {
            "server_id": "fake",
            "server_version": "v1",
            "tool_name": "metadata",
            "tool_version": "v1",
            "descriptor_hash": "a" * 64,
        },
        "call_id": "c1",
        "tenant_id": "a",
        "snapshot_id": "s1",
        "data": {"count": 1},
    }


@pytest.mark.parametrize(
    "changes",
    [
        {"name": ""},
        {"name": "a" * 129},
        {"name": "../tool"},
        {"name": "tool name"},
        {"version": ""},
        {"read_only": "true"},
        {"read_only": 1},
        {"unknown": "field"},
        {"description": "a" * 2049},
    ],
)
def test_descriptor_rejects_invalid_metadata(changes: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        MCPToolDescriptor.model_validate(descriptor().model_dump() | changes)


def test_descriptor_repr_hides_description_and_schemas() -> None:
    text = repr(descriptor())
    assert "Private" not in text and "input_schema" not in text and "output_schema" not in text


def test_catalog_is_bounded() -> None:
    with pytest.raises(ValidationError):
        MCPCatalog(server_id="fake", server_version="v1", tools=(descriptor(),) * 65)


def test_failed_reply_has_no_partial_data() -> None:
    with pytest.raises(ValidationError):
        MCPReply.model_validate(reply_payload() | {"error_code": ErrorCode.TIMEOUT})


@pytest.mark.parametrize(
    "changes",
    [
        {"data_ref": "foreign-ref"},
        {"evidence_refs": ("unchecked",)},
        {"status": ToolStatus.ERROR, "error_code": ErrorCode.FORBIDDEN},
    ],
)
def test_inline_result_does_not_claim_external_ref_or_error_support(
    changes: dict[str, object],
) -> None:
    with pytest.raises(ValidationError):
        MCPToolResult.model_validate(reply_payload() | {"status": ToolStatus.SUCCESS} | changes)


@pytest.mark.parametrize("timeout", [True, "30", float("nan"), float("inf")])
def test_timeout_requires_finite_number(timeout: object) -> None:
    with pytest.raises(ValidationError):
        MCPLimits.model_validate({"timeout_seconds": timeout})
