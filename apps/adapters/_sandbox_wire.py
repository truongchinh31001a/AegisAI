"""Shared strict metadata for the restricted mock-only launcher RPC."""

from typing import Literal

from pydantic import Field, JsonValue

from aegis.core.contracts import Contract
from aegis.core.sandbox_runtime import RuntimeID

PROTOCOL = "aegis-runtime-mock-v2"
type RuntimeOperation = Literal[
    "preflight",
    "create",
    "inspect",
    "stage",
    "start",
    "poll",
    "collect",
    "signal",
    "remove",
    "reconcile",
]


class RuntimeRPCRequest(Contract):
    protocol: Literal["aegis-runtime-mock-v2"]
    request_id: RuntimeID
    operation: RuntimeOperation
    payload: dict[str, JsonValue] = Field(repr=False)


def json_metadata(content_type: str, content_encoding: str) -> bool:
    parts = [p.strip().lower() for p in content_type.split(";")]
    return parts in (
        ["application/json"],
        ["application/json", "charset=utf-8"],
    ) and content_encoding.strip().lower() in {"", "identity"}
