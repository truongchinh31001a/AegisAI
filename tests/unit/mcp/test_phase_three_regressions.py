"""P3-05: concrete boundary regressions, not live-security acceptance evidence."""

from collections.abc import Mapping

import httpx
import pytest
from jsonschema import Draft202012Validator
from pydantic import ValidationError

from aegis.core.bnpl import COLUMNS, BNPLFlaggedResult, BNPLLimits
from aegis.core.contracts import Principal, Role
from aegis.core.errors import AegisError, InvalidInputError, ProviderUnavailableError
from aegis.core.mcp import MCPAuthorization, MCPOperation, MCPToolBinding
from aegis.mcp.bnpl import SERVER_ID
from aegis.mcp.data_refs import InMemoryMCPDataStore
from aegis.mcp.gateway import ReadOnlyMCPGateway
from aegis.mcp.policy import InMemoryReadOnlyPolicy
from apps.adapters.mcp_http import MCPHTTPConfig, StreamableHTTPMCPClient
from apps.bnpl_smoke import QUERY_END, QUERY_START, bnpl_call, bnpl_principal, build_demo
from apps.data_ref_smoke import reader


def listing() -> dict[str, object]:
    return {
        "provenance": {
            "tenant_id": "A",
            "snapshot_id": "S1",
            "schema_version": "bnpl-synthetic-v1",
            "manifest_version": "v1",
            "data_checksum": "a" * 64,
            "manifest_checksum": "b" * 64,
            "model_versions": ["synthetic-m1"],
        },
        "start": QUERY_START,
        "end": QUERY_END,
        "status": "complete",
        "missing_fields": [],
        "columns": ["amount_minor"],
        "matched_rows": 1,
        "flagged_rows": 1,
        "returned_rows": 1,
        "rows": [{"amount_minor": 100}],
        "truncated": False,
    }


@pytest.mark.asyncio
async def test_http_constructor_uses_validated_config_mapping() -> None:
    demo = build_demo()
    payload = MCPHTTPConfig(
        endpoint="https://synthetic.invalid/mcp",
        tenant_id="A",
        server_id=SERVER_ID,
        server_version="v1",
    ).model_dump()
    # Same runtime boundary normalization as validate_contract, without an original
    # object supporting attribute access. It must not raise AttributeError.
    async with StreamableHTTPMCPClient(
        payload,
        bindings=demo.bindings,
        transport=httpx.MockTransport(lambda request: httpx.Response(500)),
    ):
        pass


def test_policy_constructor_indexes_validated_grant_mappings() -> None:
    demo = build_demo()
    grant: Mapping[str, object] = {
        "tenant_id": "A",
        "tool_alias": demo.bindings[1].alias,
        "roles": [Role.ANALYST],
        "snapshot_ids": ["S1"],
    }
    policy = InMemoryReadOnlyPolicy(version="bnpl-demo-v1", grants=(grant,))
    stamp = policy.authorize(
        demo.bindings[1], bnpl_principal(), operation="invoke", snapshot_id="S1"
    )
    assert stamp.tool_alias == demo.bindings[1].alias


class FailingPolicy:
    def __init__(self, stage: str, failure_type: type[Exception]) -> None:
        self.delegate = build_demo().policy
        self.stage = stage
        self.checks = 0
        self.failure_type = failure_type

    def fail(self) -> None:
        if self.failure_type is ProviderUnavailableError:
            raise ProviderUnavailableError()
        raise self.failure_type("private-policy-credential")

    def authorize(
        self,
        binding: MCPToolBinding,
        principal: Principal,
        *,
        operation: MCPOperation,
        snapshot_id: str | None,
    ) -> MCPAuthorization:
        if self.stage == "authorize":
            self.fail()
        return self.delegate.authorize(
            binding, principal, operation=operation, snapshot_id=snapshot_id
        )

    def check(
        self,
        authorization: MCPAuthorization,
        binding: MCPToolBinding,
        principal: Principal,
    ) -> None:
        self.checks += 1
        # list_tools has two checks per tool plus a final batch fence.
        if self.stage == "final" and self.checks == 7:
            self.fail()
        self.delegate.check(authorization, binding, principal)


@pytest.mark.asyncio
@pytest.mark.parametrize("stage", ["authorize", "final"])
@pytest.mark.parametrize("failure_type", [RuntimeError, ProviderUnavailableError])
async def test_discovery_policy_failure_is_typed_redacted_and_audited(
    stage: str,
    failure_type: type[Exception],
) -> None:
    demo = build_demo()
    gateway = ReadOnlyMCPGateway(
        clients={SERVER_ID: demo.client},
        bindings=demo.bindings,
        policy=FailingPolicy(stage, failure_type),
        audit=demo.audit,
    )
    with pytest.raises(ProviderUnavailableError) as caught:
        await gateway.list_tools(bnpl_principal())
    assert "private-policy" not in str(caught.value.to_dict())
    assert caught.value.usage is not None and caught.value.usage.tool_calls == 0
    assert demo.audit.events[-1].phase == "failed" and demo.client.invocation_count == 0


@pytest.mark.parametrize(
    "column,value",
    [
        ("amount_minor", "100"),
        ("amount_minor", -1),
        ("currency", "XYZ"),
        ("event_time", "2026-02-30T00:00:00Z"),
        ("prediction_score", 0),
        ("predicted_label", "unknown"),
        ("model_version", None),
    ],
)
def test_projected_result_cells_follow_transaction_types(column: str, value: object) -> None:
    payload = listing() | {"columns": [column], "rows": [{column: value}]}
    with pytest.raises(ValidationError):
        BNPLFlaggedResult.model_validate(payload)


@pytest.mark.parametrize(
    "column,value",
    [
        ("amount_minor", "100"),
        ("amount_minor", -1),
        ("currency", "XYZ"),
        ("prediction_score", 0),
        ("predicted_label", "unknown"),
        ("model_version", None),
    ],
)
def test_pinned_row_schema_validates_selected_column_values(column: str, value: object) -> None:
    binding = build_demo().bindings[2]
    payload = listing() | {"columns": [column], "rows": [{column: value}]}
    assert not Draft202012Validator(binding.descriptor.output_schema).is_valid(payload)


@pytest.mark.parametrize("row", [{}, {"amount_minor": 100, "customer_pseudonym": "unrequested"}])
def test_pinned_row_schema_enforces_declared_projection(row: dict[str, object]) -> None:
    binding = build_demo().bindings[2]
    assert not Draft202012Validator(binding.descriptor.output_schema).is_valid(
        listing() | {"rows": [row]}
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("corruption", [b"{}", b"x" * 2000])
async def test_discard_uses_registered_reservation_after_body_corruption(corruption: bytes) -> None:
    from aegis.core.mcp import MCPDataRefLimits

    store = InMemoryMCPDataStore(MCPDataRefLimits(inline_max_bytes=1))
    demo = build_demo(data_store=store)
    result = await demo.gateway.invoke(
        bnpl_call(
            "get_risk_summary",
            start=QUERY_START,
            end=QUERY_END,
            group_by="currency",
        ),
        reader(),
    )
    reference = result.reference
    assert reference is not None
    store._entries[reference.ref_id] = (reference, corruption)
    with pytest.raises(AegisError):
        await demo.gateway.resolve_data(reference, reader())
    await store.discard(reference)
    assert store.entry_count == store.total_bytes == 0


@pytest.mark.asyncio
async def test_all_allowed_projected_types_remain_valid_through_ref_resolution() -> None:
    from aegis.core.mcp import MCPDataRefLimits

    store = InMemoryMCPDataStore(MCPDataRefLimits(inline_max_bytes=1))
    demo = build_demo(limits=BNPLLimits(max_columns=9, max_rows=2), data_store=store)
    result = await demo.gateway.invoke(
        bnpl_call(
            "list_flagged_transactions",
            start=QUERY_START,
            end=QUERY_END,
            limit=2,
            columns=list(reversed(COLUMNS)),
        ),
        reader(),
    )
    assert result.reference is not None
    data = (await demo.gateway.resolve_data(result.reference, reader())).data
    typed = BNPLFlaggedResult.model_validate(data)
    assert typed.returned_rows == 2 and typed.columns == tuple(reversed(COLUMNS))
    assert typed.rows[0]["amount_minor"] == 10000 and typed.rows[0]["prediction_score"] == "0.90"


@pytest.mark.parametrize("case", ["rows", "columns", "groups"])
def test_configured_limits_apply_to_pinned_output_too(case: str) -> None:
    demo = build_demo(limits=BNPLLimits(max_rows=2, max_columns=1))
    payload = listing()
    binding = demo.bindings[2]
    if case == "rows":
        payload |= {
            "matched_rows": 3,
            "flagged_rows": 3,
            "returned_rows": 3,
            "rows": [{"amount_minor": 100}] * 3,
        }
    elif case == "columns":
        payload |= {
            "columns": ["amount_minor", "currency"],
            "rows": [{"amount_minor": 100, "currency": "USD"}],
        }
    else:
        binding = demo.bindings[1]
        payload = {
            key: payload[key] for key in ("provenance", "start", "end", "status", "missing_fields")
        }
        payload |= {
            "matched_rows": 3,
            "group_by": "day",
            "groups": [
                {
                    "group": f"2026-07-0{i}",
                    "currency": "USD",
                    "transaction_count": 1,
                    "amount_minor": 100,
                    "flagged_count": 1,
                    "flagged_amount_minor": 100,
                }
                for i in (1, 2, 3)
            ],
        }
    assert not Draft202012Validator(binding.descriptor.output_schema).is_valid(payload)


def test_projected_prediction_order_and_unavailable_null_semantics() -> None:
    payload = listing() | {
        "columns": ["event_time", "prediction_time"],
        "rows": [
            {
                "event_time": "2026-08-01T00:00:00Z",
                "prediction_time": "2026-07-31T00:00:00Z",
            }
        ],
    }
    with pytest.raises(ValidationError):
        BNPLFlaggedResult.model_validate(payload)
    unavailable = listing() | {
        "status": "unavailable",
        "missing_fields": ["amount_minor"],
        "flagged_rows": None,
        "returned_rows": 0,
        "rows": [],
    }
    assert BNPLFlaggedResult.model_validate(unavailable).status == "unavailable"


def test_duplicate_grant_mapping_does_not_hide_an_overwrite() -> None:
    grant = {
        "tenant_id": "A",
        "tool_alias": "bnpl.get_risk_summary",
        "roles": ["analyst"],
        "snapshot_ids": ["S1"],
    }
    with pytest.raises(InvalidInputError):
        InMemoryReadOnlyPolicy(version="bnpl-demo-v1", grants=(grant, grant))
