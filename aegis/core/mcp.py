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
    Usage,
)
from aegis.core.errors import ErrorCode

type MCPName = Annotated[
    str, StringConstraints(strict=True, min_length=1, max_length=128, pattern=r"^[A-Za-z0-9_.-]+$")
]
type MCPCategory = Literal["knowledge", "bnpl", "workspace"]
type MCPOperation = Literal["discover", "invoke", "resolve"]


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


class MCPDataContext(Contract):
    """Gateway-owned provenance of a validated result, never caller authority."""

    tenant_id: Identifier
    snapshot_id: MCPName
    tool_alias: MCPName
    pin: MCPToolPin
    call_id: Identifier
    request_hash: SHA256
    policy_version: Identifier


class MCPDataRef(MCPDataContext):
    ref_id: Annotated[
        str, Field(strict=True, min_length=32, max_length=32, pattern=r"^[0-9a-f]{32}$")
    ]
    checksum: SHA256
    size_bytes: Annotated[int, Field(strict=True, ge=2, le=4_194_304)]
    media_type: Literal["application/json"] = "application/json"


class MCPDataRefLimits(Contract):
    inline_max_bytes: Annotated[int, Field(strict=True, ge=1, le=4_194_304)] = 16_384
    max_result_bytes: Annotated[int, Field(strict=True, ge=2, le=4_194_304)] = 1_048_576
    max_entries: Annotated[int, Field(strict=True, ge=1, le=4096)] = 64
    max_total_bytes: Annotated[int, Field(strict=True, ge=2, le=67_108_864)] = 8_388_608

    @model_validator(mode="after")
    def coherent_caps(self) -> Self:
        if not self.inline_max_bytes <= self.max_result_bytes <= self.max_total_bytes:
            raise ValueError("Inline, per-result and total byte caps must be ordered")
        return self


class MCPResolvedData(Contract):
    reference: MCPDataRef
    data: dict[str, JsonValue] = Field(repr=False)
    usage: Usage = Field(default_factory=lambda: Usage(tool_calls=0))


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
    """Validated inline data or a gateway-issued local reference, exclusively."""

    pin: MCPToolPin
    call_id: Identifier
    tenant_id: Identifier
    snapshot_id: MCPName
    data: dict[str, JsonValue] = Field(repr=False)
    reference: MCPDataRef | None = None

    @model_validator(mode="after")
    def exclusive_delivery(self) -> Self:
        if self.status != ToolStatus.SUCCESS or self.evidence_refs:
            raise ValueError("MCP results require success without unchecked evidence references")
        if self.reference is None:
            if self.data_ref is not None:
                raise ValueError("A data_ref requires validated reference metadata")
        elif (
            self.data
            or self.data_ref != self.reference.ref_id
            or self.tenant_id != self.reference.tenant_id
            or self.snapshot_id != self.reference.snapshot_id
            or self.pin != self.reference.pin
            or self.call_id != self.reference.call_id
        ):
            raise ValueError("A reference result cannot carry inline data or mismatched provenance")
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
    ref_hash: SHA256 | None = None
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


class MCPDataStore(Protocol):
    """Trusted application storage port; consumers receive only the resolver port.

    Implementations must register metadata atomically with immutable bytes. They
    must never resolve file/HTTP URIs supplied in a reference.
    """

    @property
    def limits(self) -> MCPDataRefLimits: ...

    async def put(self, context: MCPDataContext, payload: bytes) -> MCPDataRef: ...

    async def read(self, reference: MCPDataRef) -> bytes: ...

    async def discard(self, reference: MCPDataRef) -> None: ...


class MCPDataResolver(Protocol):
    async def resolve_data(
        self,
        reference: MCPDataRef,
        principal: Principal,
        *,
        timeout_seconds: float = 30.0,
    ) -> MCPResolvedData: ...


class MCPGateway(Protocol):
    async def list_tools(self, principal: Principal) -> tuple[MCPToolView, ...]: ...

    async def invoke(self, call: ToolCall, principal: Principal) -> MCPToolResult: ...
