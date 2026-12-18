"""P3-05: actual synthetic engine -> mock HTTP -> gateway -> local ref boundaries."""

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass

import httpx
import pytest

from aegis.core.bnpl import BNPLLimits
from aegis.core.contracts import Role, ToolCall
from aegis.core.errors import ForbiddenError, ProviderUnavailableError, VerificationFailedError
from aegis.core.json import canonical_json, parse_json
from aegis.core.mcp import MCPGrant, MCPInvocation
from aegis.mcp.bnpl import SERVER_ID, SERVER_VERSION
from aegis.mcp.data_refs import InMemoryMCPDataStore
from aegis.mcp.gateway import ReadOnlyMCPGateway
from aegis.mcp.schema import tool_pin
from apps.adapters.mcp_http import (
    SCOPE,
    SERVER_INFO,
    TOOL_VERSION,
    MCPHTTPConfig,
    StreamableHTTPMCPClient,
)
from apps.bnpl_smoke import QUERY_END, QUERY_START, BNPLDemo, bnpl_call, bnpl_principal, build_demo
from apps.data_ref_smoke import large_fixture, reader


class BodyStream(httpx.AsyncByteStream):
    def __init__(self, payload: bytes, *, failure: str) -> None:
        self.payload = payload
        self.failure = failure
        self.closed = False
        self.entered = asyncio.Event()

    async def __aiter__(self) -> AsyncIterator[bytes]:
        self.entered.set()
        yield self.payload[:16]
        if self.failure == "cancel":
            await asyncio.Event().wait()
        if self.failure == "disconnect":
            raise httpx.ReadError("private-wire-details")
        yield self.payload[16:]

    async def aclose(self) -> None:
        self.closed = True


@dataclass
class Pipeline:
    gateway: ReadOnlyMCPGateway
    server: BNPLDemo
    store: InMemoryMCPDataStore
    methods: list[str]
    streams: list[BodyStream]


def large_call() -> ToolCall:
    return bnpl_call(
        "list_flagged_transactions",
        snapshot="L1",
        start=QUERY_START,
        end=QUERY_END,
        limit=400,
        columns=[
            "transaction_id",
            "event_time",
            "amount_minor",
            "currency",
            "model_version",
            "customer_pseudonym",
        ],
    )


@asynccontextmanager
async def pipeline(failure: str = "none") -> AsyncIterator[Pipeline]:
    store = InMemoryMCPDataStore()
    server = build_demo(fixture=large_fixture(), limits=BNPLLimits(max_rows=500), data_store=store)
    methods: list[str] = []
    streams: list[BodyStream] = []

    async def handle(request: httpx.Request) -> httpx.Response:
        assert request.headers["Authorization"] == "Bearer synthetic-review-A"
        wire = parse_json(request.content.decode("utf-8"))
        assert isinstance(wire, dict)
        methods.append(wire["method"])
        meta = {SERVER_INFO: {"name": SERVER_ID, "version": SERVER_VERSION}}
        if wire["method"] == "tools/list":
            result = {
                "resultType": "complete",
                "_meta": meta,
                "tools": [
                    {
                        "name": b.descriptor.name,
                        "description": b.descriptor.description,
                        "inputSchema": b.descriptor.input_schema,
                        "outputSchema": b.descriptor.output_schema,
                        "annotations": {"readOnlyHint": True},
                        "_meta": {TOOL_VERSION: b.descriptor.version},
                    }
                    for b in server.bindings
                ],
            }
        else:
            assert wire["method"] == "tools/call"
            params = wire["params"]
            binding = next(b for b in server.bindings if b.descriptor.name == params["name"])
            scope = params["_meta"][SCOPE]
            call = ToolCall.model_validate(
                {
                    "call_id": scope["call_id"],
                    "tool_name": binding.alias,
                    "arguments": params["arguments"],
                    "idempotency_key": "synthetic-read-review",
                }
            )
            identity = reader()  # known synthetic credential scope, not tenant input
            reply = await server.client.invoke(
                MCPInvocation(
                    pin=tool_pin(binding),
                    call=call,
                    principal=identity,
                    snapshot_id=scope["snapshot_id"],
                    timeout_seconds=5,
                )
            )
            data = reply.data
            if failure == "bad_cell":
                data["rows"][0]["amount_minor"] = "100"
            elif failure == "extra_cell":
                data["rows"][0]["prediction_score"] = "0.90"
            elif failure == "missing_cell":
                del data["rows"][0]["amount_minor"]
            elif failure == "row_quota":
                data["rows"] += [data["rows"][-1]] * 101
                data.update({"returned_rows": 501, "flagged_rows": 501, "matched_rows": 501})
            if failure in {"revoke", "regrant"}:
                admin = bnpl_principal(Role.ADMIN).model_copy(
                    update={"scopes": ("mcp:manage_grants",)}
                )
                server.policy.set_grant(MCPGrant(tenant_id="A", tool_alias=binding.alias), admin)
                if failure == "regrant":
                    server.policy.set_grant(
                        MCPGrant(
                            tenant_id="A",
                            tool_alias=binding.alias,
                            roles=(Role.ANALYST,),
                            snapshot_ids=("L1",),
                        ),
                        admin,
                    )
            meta[SCOPE] = {
                "tenant_id": identity.tenant_id,
                "snapshot_id": reply.snapshot_id,
                "call_id": reply.call_id,
            }
            result = {
                "resultType": "complete",
                "_meta": meta,
                "content": [],
                "structuredContent": data,
            }
        body = canonical_json({"jsonrpc": "2.0", "id": wire["id"], "result": result}).encode(
            "utf-8"
        )
        stream = BodyStream(body, failure=failure if wire["method"] == "tools/call" else "none")
        streams.append(stream)
        return httpx.Response(200, stream=stream, headers={"Content-Type": "application/json"})

    async with StreamableHTTPMCPClient(
        MCPHTTPConfig(
            endpoint="https://synthetic.invalid/mcp",
            tenant_id="A",
            server_id=SERVER_ID,
            server_version=SERVER_VERSION,
            bearer_token="synthetic-review-A",
            max_tool_result_chars=1_048_576,
        ),
        bindings=server.bindings,
        transport=httpx.MockTransport(handle),
    ) as client:
        gateway = ReadOnlyMCPGateway(
            clients={SERVER_ID: client},
            bindings=server.bindings,
            policy=server.policy,
            audit=server.audit,
            data_store=store,
        )
        yield Pipeline(gateway, server, store, methods, streams)


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["bad_cell", "extra_cell", "missing_cell", "row_quota"])
async def test_malformed_wire_rows_never_become_refs(failure: str) -> None:
    async with pipeline(failure) as run:
        with pytest.raises(VerificationFailedError) as caught:
            await run.gateway.invoke(large_call(), reader())
        assert caught.value.usage is not None and caught.value.usage.tool_calls == 1
        assert run.store.entry_count == run.store.body_reads == 0
        assert run.methods == ["tools/list", "tools/call"]
        assert run.server.client.invocation_count == 1 and all(s.closed for s in run.streams)


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["disconnect", "revoke", "regrant"])
async def test_after_read_failures_never_publish_or_replay(failure: str) -> None:
    async with pipeline(failure) as run:
        expected = ProviderUnavailableError if failure == "disconnect" else ForbiddenError
        with pytest.raises(expected) as caught:
            await run.gateway.invoke(large_call(), reader())
        assert "private-wire" not in str(caught.value.to_dict())
        assert caught.value.usage is not None and caught.value.usage.tool_calls == 1
        assert run.store.entry_count == run.store.body_reads == 0
        assert run.methods == ["tools/list", "tools/call"] and all(s.closed for s in run.streams)


@pytest.mark.asyncio
async def test_cancel_pending_wire_body_closes_response_without_ref() -> None:
    async with pipeline("cancel") as run:
        task = asyncio.create_task(run.gateway.invoke(large_call(), reader()))
        try:
            # Let the handler finish its independently authorized business read.
            async with asyncio.timeout(5):
                while len(run.streams) < 2:
                    await asyncio.sleep(0)
                await run.streams[-1].entered.wait()
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
        finally:
            if not task.done():
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
        assert run.store.entry_count == 0 and run.methods == ["tools/list", "tools/call"]
        assert all(s.closed for s in run.streams)
        assert run.server.audit.events[-1].phase == "cancelled"


@pytest.mark.asyncio
async def test_verified_ref_retains_binding_through_corruption_and_revocation() -> None:
    async with pipeline() as run:
        result = await run.gateway.invoke(large_call(), reader())
        reference = result.reference
        assert reference is not None and reference.size_bytes > 65536
        data = (await run.gateway.resolve_data(reference, reader())).data
        assert data["returned_rows"] == 400 and data["rows"][0]["amount_minor"] == 100
        entry = run.store._entries[reference.ref_id]
        run.store._entries[reference.ref_id] = (reference, b"{}")
        with pytest.raises(VerificationFailedError):
            await run.gateway.resolve_data(reference, reader())
        run.store._entries[reference.ref_id] = entry
        admin = bnpl_principal(Role.ADMIN).model_copy(update={"scopes": ("mcp:manage_grants",)})
        run.server.policy.set_grant(MCPGrant(tenant_id="A", tool_alias=reference.tool_alias), admin)
        before = run.store.body_reads
        with pytest.raises(ForbiddenError):
            await run.gateway.resolve_data(reference, reader())
        assert run.store.body_reads == before
        assert run.methods == ["tools/list", "tools/call"] and all(s.closed for s in run.streams)


@pytest.mark.asyncio
async def test_viewer_denied_before_any_mock_http_or_business_read() -> None:
    async with pipeline() as run:
        viewer = reader().model_copy(update={"roles": (Role.VIEWER,)})
        with pytest.raises(ForbiddenError):
            await run.gateway.invoke(large_call(), viewer)
        assert run.methods == [] and run.server.client.invocation_count == 0
        assert run.store.entry_count == run.store.body_reads == 0
