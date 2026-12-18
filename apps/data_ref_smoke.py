"""Explicit large synthetic result/reference composition; no live infrastructure."""

import asyncio
from hashlib import sha256

from pydantic import JsonValue

from aegis.core.bnpl import BNPLFixture, BNPLLimits, BNPLSnapshotSource, BNPLTransaction
from aegis.core.contracts import Principal, Role
from aegis.core.errors import ForbiddenError
from aegis.core.json import canonical_json
from aegis.core.mcp import MCPGrant
from aegis.mcp.data_refs import InMemoryMCPDataStore
from apps.bnpl_smoke import (
    QUERY_END,
    QUERY_START,
    bnpl_call,
    bnpl_principal,
    build_demo,
    load_bnpl_fixture,
)


def large_fixture() -> BNPLFixture:
    """Recipe large-synthetic-v1: 400 public rows based on the pinned fixture schema."""
    source = load_bnpl_fixture().snapshots[0]
    template = source.rows[1].model_dump()
    rows = tuple(
        BNPLTransaction.model_validate(
            template
            | {
                "snapshot_id": "L1",
                "transaction_id": f"large-tx-{index:04d}",
                "event_time": "2026-08-01T00:00:00Z",
                "prediction_time": "2026-08-01T00:00:00Z",
                "amount_minor": 100 + index,
                "predicted_label": "flagged",
                "customer_pseudonym": "synthetic-" + "x" * 110,
            }
        )
        for index in range(400)
    )
    prepared = BNPLSnapshotSource.model_validate(
        source.model_dump()
        | {
            "snapshot_id": "L1",
            "rows": rows,
        }
    )
    return BNPLFixture(version="bnpl-synthetic-v1", snapshots=(prepared,))


def reader() -> Principal:
    principal = bnpl_principal()
    return principal.model_copy(update={"scopes": principal.scopes + ("mcp:resolve",)})


async def run_smoke() -> dict[str, JsonValue]:
    store = InMemoryMCPDataStore()
    demo = build_demo(
        fixture=large_fixture(),
        limits=BNPLLimits(max_rows=500),
        data_store=store,
    )
    principal = reader()
    result = await demo.gateway.invoke(
        bnpl_call(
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
        ),
        principal,
    )
    reference = result.reference
    assert reference is not None
    resolved = await demo.gateway.resolve_data(reference, principal)
    verified = (
        sha256(canonical_json(resolved.data).encode("utf-8")).hexdigest() == reference.checksum
    )
    before = store.body_reads
    admin = bnpl_principal(Role.ADMIN).model_copy(update={"scopes": ("mcp:manage_grants",)})
    demo.policy.set_grant(MCPGrant(tenant_id="A", tool_alias=reference.tool_alias), admin)
    try:
        await demo.gateway.resolve_data(reference, principal)
    except ForbiddenError:
        denied = True
    else:
        denied = False
    return {
        "mode": "synthetic-offline",
        "recipe": "large-synthetic-v1",
        "reference": reference.model_dump(mode="json"),
        "inline_data": result.data,
        "resolved_rows": resolved.data["returned_rows"],
        "checksum_verified": verified,
        "revoked_read_denied": denied,
        "denied_body_reads": store.body_reads - before,
        "tool_calls": demo.client.invocation_count,
        "stored_entries": store.entry_count,
    }


def main() -> None:
    print(canonical_json(asyncio.run(run_smoke())))


if __name__ == "__main__":
    main()
