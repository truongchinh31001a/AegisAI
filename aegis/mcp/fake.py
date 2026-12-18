"""Deterministic in-memory MCP ports. No filesystem, database, network or process I/O."""

from collections.abc import Mapping

from pydantic import JsonValue

from aegis.core.errors import ForbiddenError, VerificationFailedError
from aegis.core.json import canonical_json, parse_json
from aegis.core.mcp import MCPAuditEvent, MCPCatalog, MCPInvocation, MCPReply
from aegis.mcp.schema import descriptor_hash


class FakeMCPClient:
    """Fixtures are keyed by (tenant, native tool, snapshot), never caller tenant args.

    The request ledger is test-only data, not production audit telemetry. Scripted
    output may intentionally violate schemas so gateway contract tests can detect it.
    """

    def __init__(
        self,
        catalog: MCPCatalog,
        *,
        data: Mapping[tuple[str, str, str], dict[str, JsonValue]],
    ) -> None:
        self._catalog = catalog.model_copy(deep=True)
        self._data = {key: canonical_json(value) for key, value in data.items()}
        self._requests: list[MCPInvocation] = []
        self.discovery_calls = 0

    @property
    def requests(self) -> tuple[MCPInvocation, ...]:
        return tuple(request.model_copy(deep=True) for request in self._requests)

    async def list_tools(self, *, timeout_seconds: float) -> MCPCatalog:
        self.discovery_calls += 1
        return self._catalog.model_copy(deep=True)

    async def invoke(self, request: MCPInvocation) -> MCPReply:
        request = MCPInvocation.model_validate(request).model_copy(deep=True)
        self._requests.append(request)
        tools = [tool for tool in self._catalog.tools if tool.name == request.pin.tool_name]
        if (
            self._catalog.server_id != request.pin.server_id
            or self._catalog.server_version != request.pin.server_version
            or len(tools) != 1
            or tools[0].version != request.pin.tool_version
            or descriptor_hash(tools[0]) != request.pin.descriptor_hash
        ):
            raise VerificationFailedError()
        if (
            not tools[0].read_only
            or request.call.arguments.get("snapshot_id") != request.snapshot_id
        ):
            raise ForbiddenError()
        key = (request.principal.tenant_id, request.pin.tool_name, request.snapshot_id)
        if key not in self._data:
            raise ForbiddenError()
        value = parse_json(self._data[key])
        if not isinstance(value, dict):
            raise VerificationFailedError()
        return MCPReply(
            pin=request.pin,
            call_id=request.call.call_id,
            tenant_id=request.principal.tenant_id,
            snapshot_id=request.snapshot_id,
            data=value,
        )


class InMemoryMCPAuditSink:
    """Bounded test sink. Durable audit storage belongs in an application adapter."""

    def __init__(self, *, capacity: int = 4096) -> None:
        if isinstance(capacity, bool) or not isinstance(capacity, int) or capacity < 1:
            raise ValueError("capacity must be a positive integer")
        self._capacity = capacity
        self._events: list[MCPAuditEvent] = []

    @property
    def events(self) -> tuple[MCPAuditEvent, ...]:
        return tuple(self._events)

    def append(self, event: MCPAuditEvent) -> None:
        if len(self._events) >= self._capacity:
            raise RuntimeError("audit capacity reached")
        self._events.append(MCPAuditEvent.model_validate(event))
