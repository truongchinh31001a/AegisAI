"""Explicit versioned synthetic BNPL composition; no network, database or model."""

import asyncio
from dataclasses import dataclass
from hashlib import sha256
from importlib.resources import files
from pathlib import Path

from pydantic import JsonValue

from aegis.core.bnpl import BNPLFixture, BNPLLimits
from aegis.core.contracts import Principal, Role, ToolCall, validate_contract
from aegis.core.errors import ForbiddenError, VerificationFailedError
from aegis.core.json import canonical_json, parse_json
from aegis.core.mcp import MCPDataStore, MCPGrant, MCPToolBinding
from aegis.mcp.bnpl import SERVER_ID, SyntheticBNPLClient, bnpl_bindings, prepare_bnpl_snapshot
from aegis.mcp.fake import InMemoryMCPAuditSink
from aegis.mcp.gateway import ReadOnlyMCPGateway
from aegis.mcp.policy import InMemoryReadOnlyPolicy

FIXTURE_SHA256 = "5181a263868d4249b1c8b6ef40d2d4fee02976991092038dfef87c21180b6bca"
QUERY_START = "2026-07-01T00:00:00Z"
QUERY_END = "2026-10-01T00:00:00Z"


def load_bnpl_fixture() -> BNPLFixture:
    resource = files("aegis.mcp").joinpath("data/bnpl_synthetic_v1.json")
    if resource.is_file():
        payload = resource.read_bytes()
    else:
        payload = (
            Path(__file__).resolve().parents[1] / "fixtures/bnpl/synthetic_v1.json"
        ).read_bytes()
    if len(payload) > 262_144 or sha256(payload).hexdigest() != FIXTURE_SHA256:
        raise VerificationFailedError()
    return validate_contract(BNPLFixture, parse_json(payload.decode("utf-8")))


def bnpl_principal(role: Role = Role.ANALYST, *, tenant: str = "A") -> Principal:
    return Principal(
        user_id=f"synthetic-{tenant}-{role.value}",
        tenant_id=tenant,
        roles=(role,),
        scopes=("mcp:discover", "mcp:invoke", "mcp:bnpl:read"),
        policy_version="bnpl-demo-v1",
    )


def bnpl_call(name: str, *, snapshot: str = "S1", **arguments: JsonValue) -> ToolCall:
    payload: dict[str, JsonValue] = {"snapshot_id": snapshot}
    payload.update(arguments)
    return ToolCall(
        call_id=f"synthetic-{name}",
        tool_name=f"bnpl.{name}",
        idempotency_key=f"synthetic-{name}",
        arguments=payload,
    )


@dataclass(frozen=True)
class BNPLDemo:
    gateway: ReadOnlyMCPGateway
    client: SyntheticBNPLClient
    policy: InMemoryReadOnlyPolicy
    audit: InMemoryMCPAuditSink
    bindings: tuple[MCPToolBinding, ...]


def build_demo(
    *,
    fixture: BNPLFixture | None = None,
    limits: BNPLLimits | None = None,
    data_store: MCPDataStore | None = None,
) -> BNPLDemo:
    fixture = load_bnpl_fixture() if fixture is None else validate_contract(BNPLFixture, fixture)
    bindings = bnpl_bindings(limits)
    policy = InMemoryReadOnlyPolicy(
        version="bnpl-demo-v1",
        grants=tuple(
            MCPGrant(
                tenant_id=tenant,
                tool_alias=binding.alias,
                roles=(Role.ANALYST, Role.ADMIN),
                snapshot_ids=tuple(
                    sorted({s.snapshot_id for s in fixture.snapshots if s.tenant_id == tenant})
                ),
            )
            for tenant in sorted({s.tenant_id for s in fixture.snapshots})
            for binding in bindings
        ),
    )
    client = SyntheticBNPLClient(
        tuple(prepare_bnpl_snapshot(source) for source in fixture.snapshots),
        policy=policy,
        limits=limits,
        result_limits=data_store.limits if data_store is not None else None,
    )
    audit = InMemoryMCPAuditSink()
    gateway = ReadOnlyMCPGateway(
        clients={SERVER_ID: client},
        bindings=bindings,
        policy=policy,
        audit=audit,
        data_store=data_store,
    )
    return BNPLDemo(gateway, client, policy, audit, bindings)


async def run_smoke() -> dict[str, JsonValue]:
    demo = build_demo()
    analyst = bnpl_principal()
    manifest = await demo.gateway.invoke(bnpl_call("get_data_manifest"), analyst)
    summary = await demo.gateway.invoke(
        bnpl_call(
            "get_risk_summary",
            start=QUERY_START,
            end=QUERY_END,
            group_by="currency",
        ),
        analyst,
    )
    flagged = await demo.gateway.invoke(
        bnpl_call(
            "list_flagged_transactions",
            start=QUERY_START,
            end=QUERY_END,
            limit=2,
            columns=["transaction_id", "event_time", "amount_minor", "currency", "predicted_label"],
        ),
        analyst,
    )
    before = demo.client.invocation_count
    try:
        await demo.gateway.invoke(bnpl_call("get_data_manifest"), bnpl_principal(Role.VIEWER))
    except ForbiddenError:
        denied = True
    else:
        denied = False
    return {
        "mode": "synthetic-offline",
        "fixture_sha256": FIXTURE_SHA256,
        "manifest": manifest.data,
        "summary": summary.data,
        "flagged": flagged.data,
        "viewer_denied": denied,
        "denied_invocations": demo.client.invocation_count - before,
        "tool_calls": demo.client.invocation_count,
        "audit_events": len(demo.audit.events),
    }


def main() -> None:
    print(canonical_json(asyncio.run(run_smoke())))


if __name__ == "__main__":
    main()
