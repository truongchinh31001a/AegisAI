"""MCP-02/03/06 synthetic semantics, integrity, quotas and independent AT-04 oracle."""

import asyncio
import json
from pathlib import Path

import pytest
from pydantic import ValidationError

from aegis.core.bnpl import (
    BNPLFixture,
    BNPLFlaggedResult,
    BNPLLimits,
    BNPLManifest,
    BNPLSnapshot,
    BNPLSnapshotSource,
    BNPLSummaryResult,
    BNPLTransaction,
)
from aegis.core.contracts import Principal, Role, ToolCall
from aegis.core.errors import (
    BudgetExceededError,
    ForbiddenError,
    InvalidInputError,
    VerificationFailedError,
)
from aegis.core.json import canonical_json, parse_json
from aegis.core.mcp import MCPGrant, MCPInvocation
from aegis.mcp.bnpl import SyntheticBNPLClient, bnpl_bindings, prepare_bnpl_snapshot
from aegis.mcp.schema import checked_schema, tool_pin
from apps.bnpl_smoke import (
    QUERY_END,
    QUERY_START,
    BNPLDemo,
    bnpl_call,
    bnpl_principal,
    build_demo,
    load_bnpl_fixture,
)


@pytest.fixture
def demo() -> BNPLDemo:
    return build_demo()


def summary(snapshot: str = "S1", **changes: object) -> ToolCall:
    request = bnpl_call(
        "get_risk_summary",
        snapshot=snapshot,
        start=QUERY_START,
        end=QUERY_END,
        group_by="currency",
    )
    request.arguments.update(changes)
    return request


def flagged(snapshot: str = "S1", **changes: object) -> ToolCall:
    request = bnpl_call(
        "list_flagged_transactions",
        snapshot=snapshot,
        start=QUERY_START,
        end=QUERY_END,
        limit=100,
        columns=["transaction_id", "event_time", "amount_minor", "currency"],
    )
    request.arguments.update(changes)
    return request


@pytest.mark.asyncio
@pytest.mark.parametrize("tenant,snapshot", [("A", "S1"), ("B", "S1"), ("A", "S2")])
async def test_fixed_independent_oracles(demo: BNPLDemo, tenant: str, snapshot: str) -> None:
    path = Path(__file__).resolve().parents[3] / "fixtures/bnpl/oracles_v1.json"
    oracle = json.loads(path.read_text())[f"{tenant}_{snapshot}"]
    principal = bnpl_principal(tenant=tenant)
    result = await demo.gateway.invoke(summary(snapshot), principal)
    assert result.data["matched_rows"] == oracle["matched_rows"]
    assert result.data["groups"] == oracle["groups"]
    assert result.data["status"] == "complete"
    listed = await demo.gateway.invoke(flagged(snapshot), principal)
    assert [r["transaction_id"] for r in listed.data["rows"]] == oracle["flagged_ids"]
    assert listed.data["provenance"]["tenant_id"] == tenant


@pytest.mark.asyncio
async def test_manifest_versions_and_source_semantics(demo: BNPLDemo) -> None:
    result = await demo.gateway.invoke(bnpl_call("get_data_manifest"), bnpl_principal())
    manifest = BNPLManifest.model_validate(result.data["manifest"])
    assert manifest.row_count == 5 and manifest.snapshot_id == "S1"
    assert manifest.manifest_version == "v1" and manifest.schema_version == "bnpl-synthetic-v1"
    assert manifest.label_semantics == "synthetic_flag_not_credit_risk"
    assert manifest.prediction_horizon == "not_applicable_synthetic"
    assert manifest.amount_unit == "minor_units_scale_2" and manifest.model_versions == (
        "synthetic-m1",
    )
    changed = await demo.gateway.invoke(
        bnpl_call("get_data_manifest", snapshot="S2"), bnpl_principal()
    )
    assert changed.data["manifest"]["data_checksum"] != manifest.data_checksum
    assert changed.data["manifest"]["model_versions"] == ["synthetic-m2"]
    assert (await demo.gateway.invoke(summary(), bnpl_principal())).data["groups"][0][
        "amount_minor"
    ] == 60000


@pytest.mark.asyncio
async def test_start_inclusive_end_exclusive_and_labels_not_scores(demo: BNPLDemo) -> None:
    result = await demo.gateway.invoke(flagged(), bnpl_principal())
    assert [row["transaction_id"] for row in result.data["rows"]] == ["tx-01", "tx-03"]
    edge = await demo.gateway.invoke(
        summary(start="2026-09-30T23:59:59Z", end="2026-10-01T00:00:00Z"), bnpl_principal()
    )
    assert edge.data["groups"][0]["amount_minor"] == 30000
    assert edge.data["matched_rows"] == 1


@pytest.mark.asyncio
async def test_day_groups_are_deterministic_and_always_currency_partitioned(demo: BNPLDemo) -> None:
    result = await demo.gateway.invoke(summary("S2", group_by="day"), bnpl_principal())
    assert [(g["group"], g["currency"]) for g in result.data["groups"]] == [
        ("2026-07-01", "USD"),
        ("2026-08-20", "EUR"),
        ("2026-09-20", "USD"),
    ]


@pytest.mark.asyncio
async def test_requested_projection_and_explicit_partial_limit(demo: BNPLDemo) -> None:
    result = await demo.gateway.invoke(
        flagged(limit=1, columns=["transaction_id"]), bnpl_principal()
    )
    assert result.data["rows"] == [{"transaction_id": "tx-01"}]
    assert result.data["status"] == "partial" and result.data["truncated"] is True
    assert result.data["returned_rows"] == 1 and result.data["flagged_rows"] == 2
    assert result.data["matched_rows"] == 3
    assert "customer_pseudonym" not in canonical_json(result.data)


@pytest.mark.asyncio
@pytest.mark.parametrize("snapshot,missing", [("S3", "amount_minor"), ("S4", "predicted_label")])
async def test_missing_numeric_inputs_are_unavailable_without_invented_totals(
    demo: BNPLDemo,
    snapshot: str,
    missing: str,
) -> None:
    result = await demo.gateway.invoke(summary(snapshot), bnpl_principal())
    assert result.data["status"] == "unavailable" and result.data["groups"] == []
    assert result.data["missing_fields"] == [missing]
    BNPLSummaryResult.model_validate(result.data)


@pytest.mark.asyncio
async def test_missing_projection_can_reduce_scope_but_missing_label_cannot(demo: BNPLDemo) -> None:
    unavailable = await demo.gateway.invoke(flagged("S3"), bnpl_principal())
    assert unavailable.data["status"] == "unavailable" and unavailable.data["rows"] == []
    assert unavailable.data["flagged_rows"] is None
    reduced = await demo.gateway.invoke(flagged("S3", columns=["transaction_id"]), bnpl_principal())
    assert reduced.data["status"] == "complete" and reduced.data["rows"] == [
        {"transaction_id": "tx-09"}
    ]
    missing_label = await demo.gateway.invoke(
        flagged("S4", columns=["transaction_id"]), bnpl_principal()
    )
    assert (
        missing_label.data["status"] == "unavailable" and missing_label.data["flagged_rows"] is None
    )
    BNPLFlaggedResult.model_validate(missing_label.data)


@pytest.mark.asyncio
async def test_empty_valid_range_is_explicitly_empty(demo: BNPLDemo) -> None:
    changes = {"start": "2026-07-02T00:00:00Z", "end": "2026-07-03T00:00:00Z"}
    result = await demo.gateway.invoke(summary(**changes), bnpl_principal())
    assert result.data["status"] == "complete" and result.data["matched_rows"] == 0
    assert result.data["groups"] == []
    result = await demo.gateway.invoke(flagged(**changes), bnpl_principal())
    assert result.data["status"] == "complete" and result.data["flagged_rows"] == 0
    assert result.data["rows"] == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "changes",
    [
        {"limit": 0},
        {"limit": 101},
        {"limit": True},
        {"columns": []},
        {"columns": ["tenant_id"]},
        {"columns": ["transaction_id", "transaction_id"]},
        {
            "columns": [
                "transaction_id",
                "event_time",
                "amount_minor",
                "currency",
                "predicted_label",
                "model_version",
                "prediction_time",
            ]
        },
        {"sql": "UPDATE transactions SET amount=0"},
        {"tenant_id": "B"},
        {"start": "2026-07-01"},
        {"end": "2026-10-01T00:00:00+00:00"},
    ],
)
async def test_schema_quotas_and_spoofing_block_before_client_dispatch(
    demo: BNPLDemo,
    changes: dict[str, object],
) -> None:
    with pytest.raises(InvalidInputError):
        await demo.gateway.invoke(flagged(**changes), bnpl_principal())
    assert (
        demo.client.invocation_count == demo.client.snapshot_reads == demo.client.rows_scanned == 0
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "changes",
    [
        {"start": QUERY_END},
        {"end": QUERY_START},
        {"start": "2026-02-30T00:00:00Z"},
        {"start": "2026-06-30T23:59:59Z"},  # 92 days + 1 second
    ],
)
async def test_semantic_date_checks_block_before_snapshot_access(
    demo: BNPLDemo,
    changes: dict[str, object],
) -> None:
    with pytest.raises(InvalidInputError):
        await demo.gateway.invoke(summary(**changes), bnpl_principal())
    # Calendar/range relationships cannot be expressed by the offline schema profile.
    assert demo.client.invocation_count == 1 and demo.client.snapshot_reads == 0
    assert demo.client.rows_scanned == 0


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "start,end",
    [
        ("2026-05-31T23:59:59Z", "2026-06-02T00:00:00Z"),
        ("2026-10-01T00:00:00Z", "2026-10-02T00:00:01Z"),
    ],
)
async def test_query_cannot_claim_coverage_outside_snapshot(
    demo: BNPLDemo,
    start: str,
    end: str,
) -> None:
    with pytest.raises(InvalidInputError):
        await demo.gateway.invoke(summary(start=start, end=end), bnpl_principal())
    assert demo.client.rows_scanned == 0


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "identity",
    [
        bnpl_principal(Role.VIEWER),
        bnpl_principal(tenant="unknown"),
        bnpl_principal().model_copy(update={"scopes": ()}),
        bnpl_principal().model_copy(update={"policy_version": "old"}),
    ],
)
async def test_gateway_denial_has_zero_client_and_data_access(
    demo: BNPLDemo,
    identity: Principal,
) -> None:
    with pytest.raises(ForbiddenError):
        await demo.gateway.invoke(summary(), identity)
    assert (
        demo.client.invocation_count == demo.client.snapshot_reads == demo.client.rows_scanned == 0
    )
    assert demo.audit.events[-1].phase == "denied"


@pytest.mark.asyncio
async def test_server_independently_rejects_direct_viewer_and_ungranted_snapshot(
    demo: BNPLDemo,
) -> None:
    for identity, snapshot in [(bnpl_principal(Role.VIEWER), "S1"), (bnpl_principal(), "unknown")]:
        binding = demo.bindings[1]
        request = MCPInvocation(
            pin=tool_pin(binding),
            call=summary(snapshot),
            principal=identity,
            snapshot_id=snapshot,
            timeout_seconds=1,
        )
        with pytest.raises(ForbiddenError):
            await demo.client.invoke(request)
    assert demo.client.snapshot_reads == demo.client.rows_scanned == 0


@pytest.mark.asyncio
async def test_summary_group_count_cap_fails_without_truncated_numbers() -> None:
    demo = build_demo(limits=BNPLLimits(max_rows=1))
    with pytest.raises(BudgetExceededError):
        await demo.gateway.invoke(summary("S2"), bnpl_principal())
    assert demo.audit.events[-1].phase == "failed"


@pytest.mark.asyncio
async def test_snapshot_integrity_detects_coherent_header_or_data_mutations(demo: BNPLDemo) -> None:
    key = ("A", "S1")
    original = demo.client._payloads[key]
    for change in ("amount", "scope", "checksum"):
        payload = parse_json(original)
        if change == "amount":
            payload["rows"][0]["amount_minor"] += 1
        elif change == "scope":
            payload["manifest"]["tenant_id"] = "B"
        else:
            payload["manifest"]["data_checksum"] = "0" * 64
        demo.client._payloads[key] = canonical_json(payload)
        with pytest.raises(VerificationFailedError):
            await demo.gateway.invoke(summary(), bnpl_principal())


@pytest.mark.asyncio
async def test_inflight_revoke_regrant_cannot_release_old_authorization(demo: BNPLDemo) -> None:
    task = asyncio.create_task(demo.gateway.invoke(summary(), bnpl_principal()))
    await asyncio.sleep(0)  # server has authorized and yielded before reading
    grant = MCPGrant(
        tenant_id="A",
        tool_alias=demo.bindings[1].alias,
        roles=(Role.ANALYST,),
        snapshot_ids=("S1",),
    )
    admin = bnpl_principal(Role.ADMIN).model_copy(update={"scopes": ("mcp:manage_grants",)})
    demo.policy.set_grant(MCPGrant(tenant_id="A", tool_alias=grant.tool_alias), admin)
    demo.policy.set_grant(grant, admin)
    with pytest.raises(ForbiddenError):
        await task
    assert demo.client.snapshot_reads == 0


@pytest.mark.asyncio
async def test_cancellation_does_not_read_or_continue(demo: BNPLDemo) -> None:
    task = asyncio.create_task(demo.gateway.invoke(summary(), bnpl_principal()))
    await asyncio.sleep(0)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert demo.client.snapshot_reads == 0 and demo.audit.events[-1].phase == "cancelled"


@pytest.mark.asyncio
async def test_repeated_reads_preserve_fixture_and_returned_data_is_detached(
    demo: BNPLDemo,
) -> None:
    before = dict(demo.client._payloads)
    result = await demo.gateway.invoke(summary(), bnpl_principal())
    result.data.clear()
    result = await demo.gateway.invoke(summary(), bnpl_principal())
    assert result.data["groups"][0]["amount_minor"] == 60000
    assert demo.client._payloads == before
    serialized = canonical_json([event.model_dump(mode="json") for event in demo.audit.events])
    assert all(secret not in serialized for secret in ("tx-01", "syn-c-", "amount_minor", "60000"))


def test_bindings_are_closed_offline_and_limit_changes_alter_pins() -> None:
    original = bnpl_bindings()
    changed = bnpl_bindings(BNPLLimits(max_date_range_days=1, max_rows=2, max_columns=1))
    for before, after in zip(original, changed, strict=True):
        assert before.category == "bnpl" and before.descriptor.read_only is True
        assert tool_pin(before) != tool_pin(after)
        checked_schema(before.descriptor.input_schema, 16384)
        checked_schema(before.descriptor.output_schema, 16384)


@pytest.mark.parametrize(
    "changes",
    [
        {"amount_minor": 0.1},
        {"amount_minor": True},
        {"amount_minor": -1},
        {"amount_minor": 100_000_000_000},
        {"prediction_score": 0.5},
        {"prediction_score": "NaN"},
        {"prediction_score": "1.01"},
        {"currency": "XYZ"},
        {"event_time": "2026-02-30T00:00:00Z"},
        {"event_time": "2026-07-01T00:00:00"},
        {"prediction_time": "2025-01-01T00:00:00Z"},
    ],
)
def test_transaction_contract_rejects_unsafe_or_ambiguous_fields(
    changes: dict[str, object],
) -> None:
    payload = load_bnpl_fixture().snapshots[0].rows[0].model_dump()
    with pytest.raises(ValidationError):
        BNPLTransaction.model_validate(payload | changes)


@pytest.mark.parametrize("case", ["duplicate_id", "tenant", "snapshot", "coverage", "unmapped"])
def test_snapshot_source_rejects_ambiguous_scope_or_mapping(case: str) -> None:
    payload = load_bnpl_fixture().snapshots[0].model_dump()
    if case == "duplicate_id":
        payload["rows"] = list(payload["rows"]) + [payload["rows"][0]]
    elif case in {"tenant", "snapshot"}:
        payload["rows"][0][f"{case}_id"] = "other"
    elif case == "coverage":
        payload["coverage_end"] = "2026-09-01T00:00:00Z"
    else:
        payload["available_columns"] = ["transaction_id", "event_time"]
    with pytest.raises(ValidationError):
        BNPLSnapshotSource.model_validate(payload)


def test_snapshot_ids_are_immutable_and_storage_caps_are_enforced(demo: BNPLDemo) -> None:
    snapshot = prepare_bnpl_snapshot(load_bnpl_fixture().snapshots[0])
    with pytest.raises(InvalidInputError):
        SyntheticBNPLClient((snapshot, snapshot), policy=demo.policy)
    with pytest.raises(BudgetExceededError):
        SyntheticBNPLClient((snapshot,), policy=demo.policy, limits=BNPLLimits(max_snapshot_rows=1))
    with pytest.raises(BudgetExceededError):
        SyntheticBNPLClient((snapshot,) * 2, policy=demo.policy, limits=BNPLLimits(max_snapshots=1))


def test_preparation_canonicalizes_order_and_detects_tampering() -> None:
    source = load_bnpl_fixture().snapshots[0]
    reversed_source = source.model_copy(update={"rows": tuple(reversed(source.rows))})
    snapshot = prepare_bnpl_snapshot(source)
    assert prepare_bnpl_snapshot(reversed_source) == snapshot
    bad = snapshot.model_dump(mode="json")
    bad["manifest"]["row_count"] += 1
    with pytest.raises(ValidationError):
        BNPLSnapshot.model_validate(bad)


@pytest.mark.parametrize(
    "changes",
    [
        {"max_rows": 0},
        {"max_rows": True},
        {"max_columns": 10},
        {"max_date_range_days": 367},
        {"max_snapshot_rows": -1},
        {"max_snapshots": 65},
    ],
)
def test_limits_are_strict_and_bounded(changes: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        BNPLLimits.model_validate(changes)


def test_fixture_cannot_redeclare_a_snapshot_key() -> None:
    source = load_bnpl_fixture().snapshots[0]
    with pytest.raises(ValidationError):
        BNPLFixture(version="bnpl-synthetic-v1", snapshots=(source, source))
