"""Actual >64KiB BNPL result through local and mock HTTP paths, no live service."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from hashlib import sha256

import httpx
import pytest

from aegis.core.bnpl import BNPLLimits
from aegis.core.contracts import ToolCall
from aegis.core.errors import BudgetExceededError
from aegis.core.json import canonical_json, parse_json
from aegis.core.mcp import MCPInvocation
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
from apps.bnpl_smoke import QUERY_END, QUERY_START, bnpl_call, build_demo
from apps.data_ref_smoke import large_fixture, reader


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
async def large_gateway(
    kind: str,
    *,
    lift_transport_cap: bool = True,
) -> AsyncIterator[tuple[ReadOnlyMCPGateway, InMemoryMCPDataStore, list[str]]]:
    store = InMemoryMCPDataStore()
    demo = build_demo(fixture=large_fixture(), limits=BNPLLimits(max_rows=500), data_store=store)
    methods: list[str] = []
    if kind == "memory":
        yield demo.gateway, store, methods
        return

    async def handle(request: httpx.Request) -> httpx.Response:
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
                    for b in demo.bindings
                ],
            }
        else:
            assert wire["method"] == "tools/call"
            params = wire["params"]
            binding = next(b for b in demo.bindings if b.descriptor.name == params["name"])
            scope = params["_meta"][SCOPE]
            call = ToolCall.model_validate(
                {
                    "call_id": scope["call_id"],
                    "tool_name": binding.alias,
                    "arguments": params["arguments"],
                    "idempotency_key": "mock-scoped-read",
                }
            )
            # Independently scoped synthetic identity; no tenant supplied in arguments.
            identity = reader()
            reply = await demo.client.invoke(
                MCPInvocation(
                    pin=tool_pin(binding),
                    call=call,
                    principal=identity,
                    snapshot_id=scope["snapshot_id"],
                    timeout_seconds=1,
                )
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
                "structuredContent": reply.data,
            }
        return httpx.Response(
            200,
            content=canonical_json(
                {
                    "jsonrpc": "2.0",
                    "id": wire["id"],
                    "result": result,
                }
            ),
            headers={"Content-Type": "application/json"},
        )

    async with StreamableHTTPMCPClient(
        MCPHTTPConfig(
            endpoint="https://synthetic.invalid/mcp",
            tenant_id="A",
            server_id=SERVER_ID,
            server_version=SERVER_VERSION,
            max_tool_result_chars=1_048_576 if lift_transport_cap else 65_536,
        ),
        bindings=demo.bindings,
        transport=httpx.MockTransport(handle),
    ) as client:
        yield (
            ReadOnlyMCPGateway(
                clients={SERVER_ID: client},
                bindings=demo.bindings,
                policy=demo.policy,
                audit=demo.audit,
                data_store=store,
            ),
            store,
            methods,
        )


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["memory", "http-mock"])
async def test_large_result_is_delivered_as_ref_and_read_explicitly(kind: str) -> None:
    async with large_gateway(kind) as (gateway, store, methods):
        result = await gateway.invoke(large_call(), reader())
        reference = result.reference
        assert reference is not None and reference.size_bytes > 65_536
        assert result.data_ref == reference.ref_id and result.data == {}
        assert len(canonical_json(result.model_dump(mode="json"))) < 2048
        before = list(methods)
        data = (await gateway.resolve_data(reference, reader())).data
        assert data["returned_rows"] == 400 and data["flagged_rows"] == 400
        assert data["rows"][0]["amount_minor"] == 100 and data["rows"][-1]["amount_minor"] == 499
        assert sha256(canonical_json(data).encode("utf-8")).hexdigest() == reference.checksum
        assert store.body_reads == 1 and methods == before
        if methods:
            assert methods == ["tools/list", "tools/call"]


@pytest.mark.asyncio
async def test_legacy_inline_limit_is_preserved_without_ref_opt_in() -> None:
    demo = build_demo(fixture=large_fixture(), limits=BNPLLimits(max_rows=500))
    with pytest.raises(BudgetExceededError):
        await demo.gateway.invoke(large_call(), reader())


@pytest.mark.asyncio
async def test_http_result_cap_must_be_explicitly_raised_for_large_delivery() -> None:
    async with large_gateway("http-mock", lift_transport_cap=False) as (gateway, store, methods):
        with pytest.raises(BudgetExceededError):
            await gateway.invoke(large_call(), reader())
        assert store.entry_count == 0 and methods == ["tools/list", "tools/call"]
