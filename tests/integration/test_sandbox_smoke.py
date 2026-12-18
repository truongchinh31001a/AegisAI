"""P4-01 fake composition with scoped P3 refs; no live BNPL or Python runtime."""

import asyncio
import json
import subprocess
import sys

import pytest

from aegis.core.contracts import Role
from aegis.core.errors import ForbiddenError
from aegis.core.mcp import MCPDataRefLimits, MCPGrant
from aegis.core.sandbox import ExecutionSpec
from aegis.mcp.data_refs import InMemoryMCPDataStore
from aegis.sandbox.fake import FakeExecution, FakeSandboxExecutor
from aegis.sandbox.policy import FakeSandboxGrant, FakeSandboxPolicy
from apps.bnpl_smoke import QUERY_END, QUERY_START, bnpl_call, bnpl_principal, build_demo
from apps.data_ref_smoke import reader
from apps.sandbox_smoke import demo_spec


@pytest.mark.asyncio
@pytest.mark.parametrize("revoke_at", ["never", "before", "during"])
async def test_original_gateway_authorizes_refs_at_both_use_boundaries(revoke_at: str) -> None:
    store = InMemoryMCPDataStore(MCPDataRefLimits(inline_max_bytes=1))
    demo = build_demo(data_store=store)
    principal = reader()
    principal = principal.model_copy(update={"scopes": principal.scopes + ("sandbox:run",)})
    reply = await demo.gateway.invoke(
        bnpl_call(
            "get_risk_summary",
            start=QUERY_START,
            end=QUERY_END,
            group_by="currency",
        ),
        principal,
    )
    assert reply.reference is not None
    request = ExecutionSpec.model_validate(
        demo_spec().model_dump()
        | {
            "user_id": principal.user_id,
            "policy_version": principal.policy_version,
        }
    )
    policy = FakeSandboxPolicy(
        policy_version=principal.policy_version,
        grants=(
            FakeSandboxGrant(
                tenant_id="A",
                user_id=principal.user_id,
                task_id=request.task_id,
                snapshot_id="S1",
            ),
        ),
    )
    executor = FakeSandboxExecutor(
        (FakeExecution(delay_seconds=0.02),), policy=policy, resolver=demo.gateway
    )

    def revoke() -> None:
        admin = bnpl_principal(Role.ADMIN).model_copy(update={"scopes": ("mcp:manage_grants",)})
        demo.policy.set_grant(MCPGrant(tenant_id="A", tool_alias=reply.reference.tool_alias), admin)

    if revoke_at == "before":
        revoke()
    running = asyncio.create_task(executor.run(request, (reply.reference,), principal))
    if revoke_at == "during":
        async with asyncio.timeout(2):
            while executor.dispatched_runs == 0:
                await asyncio.sleep(0)
        revoke()
    if revoke_at == "never":
        result = await running
        assert result.status == "SUCCEEDED" and result.backend == "fake"
        assert store.body_reads == 2
    else:
        with pytest.raises(ForbiddenError):
            await running
        assert store.body_reads == (1 if revoke_at == "during" else 0)
    assert executor.active_runs == 0
    assert executor.dispatched_runs == (0 if revoke_at == "before" else 1)


def test_fake_sandbox_cli_is_explicitly_offline() -> None:
    result = subprocess.run(
        [sys.executable, "-m", "apps.sandbox_smoke"],
        check=True,
        capture_output=True,
        text=True,
        timeout=10,
    )
    report = json.loads(result.stdout)
    assert report["mode"] == "synthetic-offline" and not result.stderr
    assert report["backend"] == "fake" and report["status"] == "SUCCEEDED"
    assert report["code_executed"] is False and report["isolation_verified"] is False
    assert report["artifact_count"] == 1 and report["active_runs"] == 0
