"""Same BNPL oracle through the in-memory port and P3-02 HTTP translation, offline."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import httpx
import pytest

from aegis.core.bnpl import BNPLFixture, BNPLLimits
from aegis.core.contracts import Role, ToolCall
from aegis.core.errors import AegisError, ForbiddenError, InvalidInputError
from aegis.core.json import canonical_json, parse_json
from aegis.core.mcp import MCPClient, MCPInvocation
from aegis.mcp.bnpl import SERVER_ID, SERVER_VERSION
from aegis.mcp.gateway import ReadOnlyMCPGateway
from aegis.mcp.schema import tool_pin
from apps.adapters.mcp_http import (
    ERROR_CODE,
    SCOPE,
    SERVER_INFO,
    TOOL_VERSION,
    MCPHTTPConfig,
    StreamableHTTPMCPClient,
)
from apps.bnpl_smoke import (
    QUERY_END,
    QUERY_START,
    BNPLDemo,
    bnpl_call,
    bnpl_principal,
    build_demo,
    load_bnpl_fixture,
)


@asynccontextmanager
async def gateway(kind: str) -> AsyncIterator[tuple[ReadOnlyMCPGateway, BNPLDemo, list[str]]]:
    demo = build_demo()
    methods: list[str] = []
    if kind == "memory":
        yield demo.gateway, demo, methods
        return

    async def handle(request: httpx.Request) -> httpx.Response:
        # This is a mock server harness, not a deployed auth/HTTP application.
        assert request.headers["Authorization"] == "Bearer synthetic-A-only"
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
                        "name": binding.descriptor.name,
                        "description": binding.descriptor.description,
                        "annotations": {"readOnlyHint": True},
                        "inputSchema": binding.descriptor.input_schema,
                        "outputSchema": binding.descriptor.output_schema,
                        "_meta": {TOOL_VERSION: binding.descriptor.version},
                    }
                    for binding in demo.bindings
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
                    "idempotency_key": "mock-read-only",
                }
            )
            identity = bnpl_principal()  # independently bound to the mock A credential
            meta[SCOPE] = {
                "tenant_id": identity.tenant_id,
                "snapshot_id": scope["snapshot_id"],
                "call_id": scope["call_id"],
            }
            result = {"resultType": "complete", "_meta": meta, "content": []}
            try:
                reply = await demo.client.invoke(
                    MCPInvocation(
                        pin=tool_pin(binding),
                        call=call,
                        principal=identity,
                        snapshot_id=scope["snapshot_id"],
                        timeout_seconds=1,
                    )
                )
                result["structuredContent"] = reply.data
            except AegisError as error:
                meta[ERROR_CODE] = error.code.value
                result["isError"] = True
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
            bearer_token="synthetic-A-only",
        ),
        bindings=demo.bindings,
        transport=httpx.MockTransport(handle),
    ) as client:
        port: MCPClient = client
        yield (
            ReadOnlyMCPGateway(
                clients={SERVER_ID: port},
                bindings=demo.bindings,
                policy=demo.policy,
                audit=demo.audit,
            ),
            demo,
            methods,
        )


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["memory", "http-mock"])
async def test_actual_bnpl_business_oracle_through_both_clients(kind: str) -> None:
    async with gateway(kind) as (api, demo, methods):
        assert len(await api.list_tools(bnpl_principal())) == 3
        manifest = await api.invoke(bnpl_call("get_data_manifest"), bnpl_principal())
        assert manifest.data["manifest"]["row_count"] == 5
        summary = await api.invoke(
            bnpl_call(
                "get_risk_summary",
                start=QUERY_START,
                end=QUERY_END,
                group_by="currency",
            ),
            bnpl_principal(),
        )
        assert summary.data["matched_rows"] == 3
        assert summary.data["groups"] == [
            {
                "group": "USD",
                "currency": "USD",
                "transaction_count": 3,
                "amount_minor": 60000,
                "flagged_count": 2,
                "flagged_amount_minor": 40000,
            }
        ]
        flagged = await api.invoke(
            bnpl_call(
                "list_flagged_transactions",
                start=QUERY_START,
                end=QUERY_END,
                limit=1,
                columns=["transaction_id"],
            ),
            bnpl_principal(),
        )
        assert flagged.data["rows"] == [{"transaction_id": "tx-01"}]
        assert flagged.data["status"] == "partial" and flagged.data["flagged_rows"] == 2
        assert (
            flagged.data["provenance"]["data_checksum"]
            == summary.data["provenance"]["data_checksum"]
        )
        before = demo.client.invocation_count
        methods_before = list(methods)
        with pytest.raises(ForbiddenError):
            await api.invoke(bnpl_call("get_data_manifest"), bnpl_principal(Role.VIEWER))
        assert demo.client.invocation_count == before and methods == methods_before


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["memory", "http-mock"])
async def test_semantic_limits_and_missing_fields_survive_transport(kind: str) -> None:
    async with gateway(kind) as (api, demo, methods):
        for start in ("2026-02-30T00:00:00Z", "2026-06-30T23:59:59Z"):
            with pytest.raises(InvalidInputError):
                await api.invoke(
                    bnpl_call(
                        "get_risk_summary",
                        start=start,
                        end=QUERY_END,
                        group_by="currency",
                    ),
                    bnpl_principal(),
                )
        assert demo.client.snapshot_reads == 0
        unavailable = await api.invoke(
            bnpl_call(
                "get_risk_summary",
                snapshot="S3",
                start=QUERY_START,
                end=QUERY_END,
                group_by="currency",
            ),
            bnpl_principal(),
        )
        assert unavailable.data["status"] == "unavailable" and unavailable.data["groups"] == []
        assert unavailable.data["missing_fields"] == ["amount_minor"]
        if methods:
            assert methods.count("tools/call") == 3


@pytest.mark.asyncio
@pytest.mark.parametrize("field", ["amount_minor", "currency", "predicted_label"])
async def test_null_values_stay_unknown(field: str) -> None:
    payload = load_bnpl_fixture().model_dump(mode="json")
    row = next(r for r in payload["snapshots"][0]["rows"] if r["transaction_id"] == "tx-01")
    row[field] = None
    demo = build_demo(fixture=BNPLFixture.model_validate(payload))
    result = await demo.gateway.invoke(
        bnpl_call(
            "get_risk_summary",
            start=QUERY_START,
            end=QUERY_END,
            group_by="currency",
        ),
        bnpl_principal(),
    )
    assert result.data["groups"] == [] and result.data["missing_fields"] == [field]
    assert result.data["status"] == "unavailable"


@pytest.mark.asyncio
async def test_zero_amount_is_observed_not_missing() -> None:
    payload = load_bnpl_fixture().model_dump(mode="json")
    row = next(r for r in payload["snapshots"][0]["rows"] if r["transaction_id"] == "tx-01")
    row["amount_minor"] = 0
    demo = build_demo(fixture=BNPLFixture.model_validate(payload))
    result = await demo.gateway.invoke(
        bnpl_call(
            "get_risk_summary",
            start=QUERY_START,
            end=QUERY_END,
            group_by="currency",
        ),
        bnpl_principal(),
    )
    group = result.data["groups"][0]
    assert result.data["status"] == "complete"
    assert group["amount_minor"] == 50000 and group["flagged_amount_minor"] == 30000
    assert group["flagged_count"] == 2


@pytest.mark.asyncio
async def test_currencies_on_same_day_cannot_be_merged() -> None:
    payload = load_bnpl_fixture().model_dump(mode="json")
    for row in payload["snapshots"][2]["rows"]:
        row["event_time"] = row["prediction_time"] = "2026-08-01T00:00:00Z"
    demo = build_demo(fixture=BNPLFixture.model_validate(payload))
    result = await demo.gateway.invoke(
        bnpl_call(
            "get_risk_summary",
            snapshot="S2",
            start=QUERY_START,
            end=QUERY_END,
            group_by="day",
        ),
        bnpl_principal(),
    )
    assert [(g["group"], g["currency"], g["amount_minor"]) for g in result.data["groups"]] == [
        ("2026-08-01", "EUR", 5000),
        ("2026-08-01", "USD", 17500),
    ]


@pytest.mark.asyncio
async def test_lower_configured_row_and_column_caps_are_pinned_and_enforced() -> None:
    demo = build_demo(limits=BNPLLimits(max_rows=1, max_columns=1))
    with pytest.raises(InvalidInputError):
        await demo.gateway.invoke(
            bnpl_call(
                "list_flagged_transactions",
                start=QUERY_START,
                end=QUERY_END,
                limit=2,
                columns=["transaction_id", "event_time"],
            ),
            bnpl_principal(),
        )
    assert demo.client.invocation_count == 0
