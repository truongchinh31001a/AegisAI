"""Internal MCP ports and contracts; these are not JSON-RPC wire messages."""

from typing import Annotated, Literal, Protocol, Self

from pydantic import Field, JsonValue, StrictBool, StringConstraints, model_validator

from aegis.core.contracts import (
    SHA256,
    Contract,
    Identifier,
    Principal,
    Role,
    ToolCall,
    ToolResult,
    ToolStatus,
)
from aegis.core.errors import ErrorCode

type MCPName = Annotated[
    str, StringConstraints(strict=True, min_length=1, max_length=128, pattern=r"^[A-Za-z0-9_.-]+$")
]
type MCPCategory = Literal["knowledge", "bnpl", "workspace"]
type MCPOperation = Literal["discover", "invoke"]


class MCPToolDescriptor(Contract):
    name: MCPName
    version: MCPName
    description: Annotated[str, Field(strict=True, max_length=2048)] = Field(repr=False)
    read_only: StrictBool
    input_schema: dict[str, JsonValue] = Field(repr=False)
    output_schema: dict[str, JsonValue] = Field(repr=False)


class MCPToolBinding(Contract):
    """Application-approved alias, server identity, schemas and authorization category."""

    alias: MCPName
    server_id: MCPName
    server_version: MCPName
    category: MCPCategory
    descriptor: MCPToolDescriptor


class MCPToolPin(Contract):
    server_id: MCPName
    server_version: MCPName
    tool_name: MCPName
    tool_version: MCPName
    descriptor_hash: SHA256


class MCPCatalog(Contract):
    server_id: MCPName
    server_version: MCPName
    tools: Annotated[tuple[MCPToolDescriptor, ...], Field(max_length=64)]


class MCPToolView(Contract):
    alias: MCPName
    category: MCPCategory
    pin: MCPToolPin
    descriptor: MCPToolDescriptor


class MCPInvocation(Contract):
    pin: MCPToolPin
    call: ToolCall = Field(repr=False)
    principal: Principal = Field(repr=False)
    snapshot_id: MCPName
    timeout_seconds: Annotated[float, Field(strict=True, gt=0, le=180)]


class MCPReply(Contract):
    pin: MCPToolPin
    call_id: Identifier
    tenant_id: Identifier
    snapshot_id: MCPName
    data: dict[str, JsonValue] = Field(default_factory=dict, repr=False)
    error_code: ErrorCode | None = None

    @model_validator(mode="after")
    def no_partial_error_data(self) -> Self:
        if self.error_code is not None and self.data:
            raise ValueError("A failed tool reply cannot contain data")
        return self


class MCPToolResult(ToolResult):
    """Validated inline read result; large external data refs are deferred."""

    pin: MCPToolPin
    call_id: Identifier
    tenant_id: Identifier
    snapshot_id: MCPName
    data: dict[str, JsonValue] = Field(repr=False)

    @model_validator(mode="after")
    def inline_success_only(self) -> Self:
        if self.status != ToolStatus.SUCCESS or self.data_ref is not None or self.evidence_refs:
            raise ValueError("MCP inline results require success without external references")
        return self


class MCPGrant(Contract):
    tenant_id: Identifier
    tool_alias: MCPName
    roles: tuple[Role, ...] = ()
    snapshot_ids: Annotated[tuple[MCPName, ...], Field(max_length=64)] = ()


class MCPAuthorization(Contract):
    principal_hash: SHA256
    tool_alias: MCPName
    snapshot_id: MCPName | None
    operation: MCPOperation
    revision: Annotated[int, Field(strict=True, ge=0)]


class MCPAuditEvent(Contract):
    """Metadata only: no arguments, schemas, results, or exception messages."""

    principal_hash: SHA256
    tenant_id: Identifier
    policy_version: Identifier
    tool_alias: MCPName | None
    call_hash: SHA256 | None = None
    operation: MCPOperation
    phase: Literal["authorized", "completed", "denied", "failed", "cancelled"]
    error_code: ErrorCode | None = None
    tool_calls: Annotated[int, Field(strict=True, ge=0, le=1)] = 0


class MCPLimits(Contract):
    timeout_seconds: Annotated[float, Field(strict=True, gt=0, le=180)] = 30.0
    max_input_chars: Annotated[int, Field(strict=True, gt=0)] = 16_384
    max_output_chars: Annotated[int, Field(strict=True, gt=0)] = 65_536
    max_schema_chars: Annotated[int, Field(strict=True, gt=0)] = 16_384


class MCPClient(Protocol):
    async def list_tools(self, *, timeout_seconds: float) -> MCPCatalog: ...

    async def invoke(self, request: MCPInvocation) -> MCPReply: ...


class MCPPolicy(Protocol):
    def authorize(
        self,
        binding: MCPToolBinding,
        principal: Principal,
        *,
        operation: MCPOperation,
        snapshot_id: str | None,
    ) -> MCPAuthorization: ...

    def check(
        self, authorization: MCPAuthorization, binding: MCPToolBinding, principal: Principal
    ) -> None: ...


class MCPAuditSink(Protocol):
    def append(self, event: MCPAuditEvent) -> None: ...


class MCPGateway(Protocol):
    async def list_tools(self, principal: Principal) -> tuple[MCPToolView, ...]: ...

    async def invoke(self, call: ToolCall, principal: Principal) -> MCPToolResult: ...
