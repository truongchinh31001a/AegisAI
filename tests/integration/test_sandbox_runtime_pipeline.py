"""Mock supervisor + actual synthetic MCP ref resolver, no live runtime/BNPL."""

import asyncio
import json
import subprocess
import sys

import httpx
import pytest

from aegis.core.contracts import Principal, Role
from aegis.core.errors import ErrorCode
from aegis.core.mcp import MCPDataRef, MCPDataRefLimits, MCPGrant, MCPResolvedData
from aegis.core.sandbox import ExecutionSpec
from aegis.core.sandbox_launcher import SandboxLaunchProfile
from aegis.core.sandbox_runtime import RuntimeTaskBudget
from aegis.mcp.data_refs import InMemoryMCPDataStore
from aegis.mcp.gateway import ReadOnlyMCPGateway
from aegis.sandbox.policy import FakeSandboxGrant, FakeSandboxPolicy
from aegis.sandbox.supervisor import SandboxSupervisor
from apps.adapters.sandbox_docker import DockerSandboxDesign, MockSandboxImage
from apps.adapters.sandbox_mock import MockLifecycleScript, MockSandboxLauncher
from apps.adapters.sandbox_runtime import MockLauncherRuntimeClient
from apps.bnpl_smoke import QUERY_END, QUERY_START, bnpl_call, bnpl_principal, build_demo
from apps.data_ref_smoke import reader
from apps.sandbox_runtime_smoke import SYNTHETIC_IMAGE
from apps.sandbox_smoke import demo_spec


class GateResolver:
    def __init__(self, gateway: ReadOnlyMCPGateway, gate_at: int | None = None) -> None:
        self.gateway = gateway
        self.gate_at = gate_at
        self.calls = 0
        self.entered = asyncio.Event()

    async def resolve_data(
        self,
        reference: MCPDataRef,
        principal: Principal,
        *,
        timeout_seconds: float = 30.0,
    ) -> MCPResolvedData:
        self.calls += 1
        if self.calls == self.gate_at:
            self.entered.set()
            await asyncio.Event().wait()
        return await self.gateway.resolve_data(
            reference, principal, timeout_seconds=timeout_seconds
        )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "revoke_at", ["never", "preflight", "create", "inspect", "stage", "start", "collect", "remove"]
)
async def test_source_rights_are_fresh_before_create_stage_start_and_publication(
    revoke_at: str,
) -> None:
    store = InMemoryMCPDataStore(MCPDataRefLimits(inline_max_bytes=1))
    demo = build_demo(data_store=store)
    principal = reader()
    principal = principal.model_copy(update={"scopes": principal.scopes + ("sandbox:run",)})
    reply = await demo.gateway.invoke(
        bnpl_call("get_risk_summary", start=QUERY_START, end=QUERY_END, group_by="currency"),
        principal,
    )
    assert reply.reference is not None
    spec = ExecutionSpec.model_validate(
        demo_spec().model_dump()
        | {
            "user_id": principal.user_id,
            "policy_version": principal.policy_version,
            "limits": {"timeout_seconds": 0.8},
        }
    )
    profile = SandboxLaunchProfile(kill_grace_seconds=0.01, cleanup_timeout_seconds=0.1)
    design = DockerSandboxDesign(image_ref=SYNTHETIC_IMAGE, profile=profile)
    image = MockSandboxImage(image_ref=SYNTHETIC_IMAGE)
    server = MockSandboxLauncher((MockLifecycleScript(),), design=design, image=image)

    async def handle(req: httpx.Request) -> httpx.Response:
        response = await server.handle_request(req)
        if req.url.path.rsplit("/", 1)[1] == revoke_at:
            admin = bnpl_principal(Role.ADMIN).model_copy(update={"scopes": ("mcp:manage_grants",)})
            demo.policy.set_grant(
                MCPGrant(tenant_id="A", tool_alias=reply.reference.tool_alias), admin
            )
        return response

    policy = FakeSandboxPolicy(
        policy_version=principal.policy_version,
        grants=(
            FakeSandboxGrant(
                tenant_id="A",
                user_id=principal.user_id,
                task_id=spec.task_id,
                snapshot_id="S1",
            ),
        ),
    )
    async with MockLauncherRuntimeClient(
        design=design, image=image, transport=httpx.MockTransport(handle)
    ) as client:
        supervisor = SandboxSupervisor(
            client, profile=profile, policy=policy, resolver=demo.gateway
        )
        result = await supervisor.run(
            spec, (reply.reference,), principal, budget=RuntimeTaskBudget(remaining_seconds=2.0)
        )
    if revoke_at == "never":
        assert result.status == "SUCCEEDED" and store.body_reads == 5
    else:
        assert result.status == "FAILED" and result.error_code == ErrorCode.FORBIDDEN
        assert result.stdout == "" and result.artifacts == ()
        assert (
            store.body_reads
            == {
                "preflight": 0,
                "create": 1,
                "inspect": 1,
                "stage": 2,
                "start": 3,
                "collect": 3,
                "remove": 4,
            }[revoke_at]
        )
    assert result.cleanup_confirmed and supervisor.occupied_slots == server.live_resources == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("at", [1, 2, 3, 4, 5])
async def test_cancel_during_each_materialization_releases_only_confirmed_clean_capacity(
    at: int,
) -> None:
    store = InMemoryMCPDataStore(MCPDataRefLimits(inline_max_bytes=1))
    demo = build_demo(data_store=store)
    principal = reader().model_copy(update={"scopes": reader().scopes + ("sandbox:run",)})
    reply = await demo.gateway.invoke(
        bnpl_call("get_risk_summary", start=QUERY_START, end=QUERY_END, group_by="currency"),
        principal,
    )
    assert reply.reference is not None
    spec = ExecutionSpec.model_validate(
        demo_spec().model_dump()
        | {
            "user_id": principal.user_id,
            "policy_version": principal.policy_version,
            "limits": {"timeout_seconds": 1.0},
        }
    )
    profile = SandboxLaunchProfile(kill_grace_seconds=0.01, cleanup_timeout_seconds=0.1)
    design = DockerSandboxDesign(image_ref=SYNTHETIC_IMAGE, profile=profile)
    image = MockSandboxImage(image_ref=SYNTHETIC_IMAGE)
    server = MockSandboxLauncher((MockLifecycleScript(),), design=design, image=image)
    resolver = GateResolver(demo.gateway, at)
    policy = FakeSandboxPolicy(
        policy_version=principal.policy_version,
        grants=(
            FakeSandboxGrant(
                tenant_id="A",
                user_id=principal.user_id,
                task_id=spec.task_id,
                snapshot_id="S1",
            ),
        ),
    )
    async with MockLauncherRuntimeClient(
        design=design, image=image, transport=httpx.MockTransport(server.handle_request)
    ) as client:
        supervisor = SandboxSupervisor(client, profile=profile, policy=policy, resolver=resolver)
        running = asyncio.create_task(
            supervisor.run(
                spec, (reply.reference,), principal, budget=RuntimeTaskBudget(remaining_seconds=2.0)
            )
        )
        await asyncio.wait_for(resolver.entered.wait(), 2)
        assert supervisor.active_runs == 1
        running.cancel()
        with pytest.raises(asyncio.CancelledError):
            await running
        assert supervisor.occupied_slots == server.live_resources == 0
        assert server.calls["create"] == (at > 1) and server.calls["start"] == (at > 3)


def test_runtime_mock_cli_reports_no_daemon_or_code_execution() -> None:
    result = subprocess.run(
        [sys.executable, "-m", "apps.sandbox_runtime_smoke"],
        check=True,
        capture_output=True,
        text=True,
        timeout=10,
    )
    report = json.loads(result.stdout)
    assert not result.stderr and report["backend"] == "mock-launcher"
    assert report["status"] == "SUCCEEDED" and report["cleanup_confirmed"] is True
    assert report["code_executed"] is report["daemon_connected"] is False
    assert report["isolation"] == "NOT_RUN" and report["executed_isolation_cases"] == 0
    assert report["occupied_slots"] == report["live_mock_resources"] == 0
