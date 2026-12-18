"""Mock lifecycle regressions, never Docker/host isolation acceptance."""

import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from hashlib import sha256

import httpx
import pytest

from aegis.core.contracts import Principal, Role
from aegis.core.errors import BudgetExceededError, ErrorCode, ForbiddenError, InvalidInputError
from aegis.core.sandbox import ExecutionArtifact, ExecutionSpec
from aegis.core.sandbox_launcher import SandboxLaunchProfile
from aegis.core.sandbox_runtime import RuntimeSample, RuntimeSupervisorConfig, RuntimeTaskBudget
from aegis.sandbox.policy import FakeSandboxPolicy
from aegis.sandbox.supervisor import SandboxSupervisor
from apps.adapters.sandbox_docker import DockerSandboxDesign, MockSandboxImage
from apps.adapters.sandbox_mock import MockLifecycleScript, MockSandboxLauncher
from apps.adapters.sandbox_runtime import MockLauncherRuntimeClient
from apps.sandbox_runtime_smoke import SYNTHETIC_IMAGE
from apps.sandbox_smoke import demo_policy, demo_principal, demo_spec

Hook = Callable[[str, httpx.Request, httpx.Response | None], Awaitable[httpx.Response | None]]
BUDGET = RuntimeTaskBudget(remaining_seconds=2.0)


def request(**changes: object) -> ExecutionSpec:
    return ExecutionSpec.model_validate(
        demo_spec().model_dump()
        | {
            "limits": {"timeout_seconds": 0.5},
        }
        | changes
    )


def artifact(**changes: object) -> ExecutionArtifact:
    return ExecutionArtifact.model_validate(
        {
            "id": "artifact",
            "tenant_id": "A",
            "task_id": "synthetic-task",
            "path_ref": "reports/a.txt",
            "mime_type": "text/plain",
            "content": "synthetic",
            "size_bytes": 9,
            "checksum": sha256(b"synthetic").hexdigest(),
        }
        | changes
    )


@dataclass
class Rig:
    server: MockSandboxLauncher
    supervisor: SandboxSupervisor
    client: MockLauncherRuntimeClient
    policy: FakeSandboxPolicy


@asynccontextmanager
async def rig(
    script: MockLifecycleScript | None = None,
    *,
    before: Hook | None = None,
    after: Hook | None = None,
    config: RuntimeSupervisorConfig | None = None,
) -> AsyncIterator[Rig]:
    profile = SandboxLaunchProfile(kill_grace_seconds=0.01, cleanup_timeout_seconds=0.1)
    design = DockerSandboxDesign(image_ref=SYNTHETIC_IMAGE, profile=profile)
    image = MockSandboxImage(image_ref=SYNTHETIC_IMAGE)
    server = MockSandboxLauncher((script or MockLifecycleScript(),) * 3, design=design, image=image)

    async def handle(req: httpx.Request) -> httpx.Response:
        op = req.url.path.rsplit("/", 1)[1]
        if before:
            response = await before(op, req, None)
            if response is not None:
                return response
        response = await server.handle_request(req)
        if after:
            replacement = await after(op, req, response)
            if replacement is not None:
                response = replacement
        return response

    policy = demo_policy()
    async with MockLauncherRuntimeClient(
        design=design, image=image, transport=httpx.MockTransport(handle)
    ) as client:
        supervisor = SandboxSupervisor(
            client,
            profile=profile,
            policy=policy,
            config=config or RuntimeSupervisorConfig(poll_interval_seconds=0.001),
        )
        yield Rig(server, supervisor, client, policy)


@pytest.mark.asyncio
async def test_success_obeys_order_collects_scoped_artifacts_and_confirms_removal() -> None:
    async with rig(MockLifecycleScript(artifacts=(artifact(),))) as r:
        result = await r.supervisor.run(request(), (), demo_principal(), budget=BUDGET)
        assert result.status == "SUCCEEDED" and result.backend == "mock-launcher"
        assert result.cleanup_confirmed and result.exit_code == 0
        assert result.stdout == "synthetic\n" and result.artifacts == (artifact(),)
        operations = [op for op, _ in r.server.events]
        assert operations == [
            "preflight",
            "create",
            "inspect",
            "stage",
            "start",
            "poll",
            "collect",
            "reconcile",
            "remove",
            "reconcile",
        ]
        assert r.supervisor.occupied_slots == r.server.live_resources == 0
        assert r.server.calls["create"] == r.server.calls["start"] == 1
        assert "synthetic\n" not in str(r.supervisor.events)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "code",
    [
        "while True: pass",
        "import os; os.fork()",
        "open('/host/secret').read()",
        "invalid Python !@#",
    ],
)
async def test_code_is_inert_even_through_stage_rpc(code: str) -> None:
    async with rig() as r:
        result = await r.supervisor.run(request(code=code), (), demo_principal(), budget=BUDGET)
        assert result.status == "SUCCEEDED" and result.stdout == "synthetic\n"
        assert code not in str(r.server.events) and code not in str(r.supervisor.events)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "phase", ["preflight", "create", "inspect", "stage", "start", "poll", "collect"]
)
@pytest.mark.parametrize("when", ["before", "after"])
async def test_disconnect_at_each_phase_never_replays_and_reconciles_ambiguous_create(
    phase: str, when: str
) -> None:
    async def fail(op: str, req: httpx.Request, response: httpx.Response | None) -> None:
        if op == phase:
            raise httpx.ReadError("private-secret-canary", request=req)

    async with rig(**{when: fail}) as r:
        result = await r.supervisor.run(request(), (), demo_principal(), budget=BUDGET)
        assert result.status == "FAILED" and result.error_code == ErrorCode.PROVIDER_UNAVAILABLE
        assert result.artifacts == () and result.stdout == ""
        assert r.supervisor.occupied_slots == r.server.live_resources == 0
        assert r.server.calls["create"] <= 1 and r.server.calls["start"] <= 1
        assert "private-secret-canary" not in result.model_dump_json()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "phase", ["preflight", "create", "inspect", "stage", "start", "poll", "collect"]
)
async def test_deadline_covers_each_phase_and_cleanup_is_not_abandoned(phase: str) -> None:
    async def block(op: str, req: httpx.Request, response: httpx.Response | None) -> None:
        if op == phase:
            await asyncio.Event().wait()

    async with rig(before=block) as r:
        result = await asyncio.wait_for(
            r.supervisor.run(
                request(limits={"timeout_seconds": 0.04}), (), demo_principal(), budget=BUDGET
            ),
            2,
        )
        assert result.status == "TIMED_OUT" and result.error_code == ErrorCode.TIMEOUT
        assert result.artifacts == () and result.cleanup_confirmed
        assert r.supervisor.occupied_slots == r.server.live_resources == 0


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "phase", ["preflight", "create", "inspect", "stage", "start", "poll", "collect"]
)
@pytest.mark.parametrize("when", ["before", "after"])
async def test_cancellation_at_every_phase_waits_for_cleanup_and_propagates(
    phase: str, when: str
) -> None:
    entered = asyncio.Event()

    async def block(op: str, req: httpx.Request, response: httpx.Response | None) -> None:
        if op == phase:
            entered.set()
            await asyncio.Event().wait()

    async with rig(**{when: block}) as r:
        running = asyncio.create_task(
            r.supervisor.run(request(), (), demo_principal(), budget=BUDGET)
        )
        await asyncio.wait_for(entered.wait(), 2)
        running.cancel()
        with pytest.raises(asyncio.CancelledError):
            await running
        assert r.supervisor.occupied_slots == r.server.live_resources == 0
        assert r.server.calls["create"] <= 1 and r.server.calls["start"] <= 1
        assert r.supervisor.events[-1][1] == "CANCELLED"


@pytest.mark.asyncio
async def test_ambiguous_create_cleanup_seals_lease_before_absent_and_rejects_late_create() -> None:
    entered = asyncio.Event()
    saved: list[httpx.Request] = []

    async def block(op: str, req: httpx.Request, response: httpx.Response | None) -> None:
        if op == "create":
            saved.append(req)
            entered.set()
            await asyncio.Event().wait()

    async with rig(before=block) as r:
        running = asyncio.create_task(
            r.supervisor.run(request(), (), demo_principal(), budget=BUDGET)
        )
        await asyncio.wait_for(entered.wait(), 2)
        running.cancel()
        with pytest.raises(asyncio.CancelledError):
            await running
        late = await r.server.handle_request(saved[0])
        assert late.status_code == 400 and r.server.live_resources == 0
        assert r.supervisor.occupied_slots == 0


@pytest.mark.asyncio
async def test_timeout_uses_one_deadline_instead_of_resetting_it_after_start() -> None:
    async def delay(op: str, req: httpx.Request, response: httpx.Response | None) -> None:
        if op in {"create", "inspect", "stage", "start"}:
            await asyncio.sleep(0.02)

    async with rig(before=delay) as r:
        result = await r.supervisor.run(
            request(limits={"timeout_seconds": 0.06}), (), demo_principal(), budget=BUDGET
        )
        assert result.status == "TIMED_OUT" and r.server.calls["start"] == 0
        assert r.supervisor.occupied_slots == r.server.live_resources == 0


@pytest.mark.asyncio
async def test_running_resource_gets_term_then_kill_after_grace() -> None:
    script = MockLifecycleScript(samples=(RuntimeSample(state="RUNNING"),), ignore_term=True)
    async with rig(script) as r:
        result = await r.supervisor.run(
            request(limits={"timeout_seconds": 0.03}), (), demo_principal(), budget=BUDGET
        )
        assert result.status == "TIMED_OUT" and result.cleanup_confirmed
        assert r.server.calls["signal"] == 2 and r.server.calls["remove"] == 1
        assert r.supervisor.occupied_slots == r.server.live_resources == 0


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "kind",
    ["remove-ack-only", "orphan", "unsettled", "unknown", "cleanup-disconnect", "kill-ack-only"],
)
async def test_unconfirmed_cleanup_quarantines_capacity_and_suppresses_success(kind: str) -> None:
    script = MockLifecycleScript(
        artifacts=(artifact(),),
        retain_on_remove=kind == "remove-ack-only",
        orphan_after_remove=kind == "orphan",
        ignore_term=kind == "kill-ack-only",
        ignore_kill=kind == "kill-ack-only",
        samples=(RuntimeSample(state="RUNNING"),)
        if kind == "kill-ack-only"
        else (RuntimeSample(state="EXITED", exit_code=0),),
    )

    async def alter(
        op: str, req: httpx.Request, response: httpx.Response | None
    ) -> httpx.Response | None:
        if op != "reconcile":
            return None
        if kind == "cleanup-disconnect":
            raise httpx.ConnectError("private", request=req)
        assert response is not None
        wire = response.json()
        if kind == "unsettled":
            wire["result"]["creation_settled"] = False
        elif kind == "unknown":
            wire["result"].update(state="UNKNOWN", handle=None, no_descendants=False)
        return httpx.Response(200, json=wire)

    async with rig(script, after=alter) as r:
        result = await r.supervisor.run(
            request(limits={"timeout_seconds": 0.03}), (), demo_principal(), budget=BUDGET
        )
        assert result.status == "QUARANTINED" and not result.cleanup_confirmed
        assert result.artifacts == () and result.stdout == ""
        assert (
            r.supervisor.active_runs == 0
            and r.supervisor.quarantined_runs == r.supervisor.occupied_slots == 1
        )
        before = r.server.calls.copy()
        with pytest.raises(BudgetExceededError):
            await r.supervisor.run(
                request(execution_id="second"), (), demo_principal(), budget=BUDGET
            )
        assert r.server.calls == before


@pytest.mark.asyncio
async def test_repeated_cancellation_during_cleanup_does_not_cancel_owned_cleanup_task() -> None:
    entered = asyncio.Event()
    release = asyncio.Event()
    aborted = False

    async def block(op: str, req: httpx.Request, response: httpx.Response | None) -> None:
        nonlocal aborted
        if op == "remove":
            entered.set()
            try:
                await release.wait()
            except asyncio.CancelledError:
                aborted = True
                raise

    async with rig(before=block) as r:
        running = asyncio.create_task(
            r.supervisor.run(request(), (), demo_principal(), budget=BUDGET)
        )
        await asyncio.wait_for(entered.wait(), 2)
        running.cancel()
        await asyncio.sleep(0)
        running.cancel()
        await asyncio.sleep(0)
        assert r.supervisor.active_runs == 1 and not aborted
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await running
        assert not aborted and r.supervisor.occupied_slots == r.server.live_resources == 0


@pytest.mark.asyncio
async def test_cleanup_has_its_own_deadline_and_leaves_no_detached_cleanup_task() -> None:
    async def block(op: str, req: httpx.Request, response: httpx.Response | None) -> None:
        if op == "remove":
            await asyncio.Event().wait()

    async with rig(before=block) as r:
        result = await asyncio.wait_for(
            r.supervisor.run(request(), (), demo_principal(), budget=BUDGET), 2
        )
        assert result.status == "QUARANTINED" and r.supervisor.occupied_slots == 1
        assert not any(
            t.get_coro().__qualname__.endswith("SandboxSupervisor._cleanup")
            for t in asyncio.all_tasks()
        )


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["scope", "tenant", "viewer", "stale-policy"])
async def test_initial_denial_has_zero_transport_dispatch(kind: str) -> None:
    principal: Principal = demo_principal()
    changes = (
        {"scopes": ()}
        if kind == "scope"
        else {"tenant_id": "B"}
        if kind == "tenant"
        else {"roles": (Role.VIEWER,)}
        if kind == "viewer"
        else {"policy_version": "old"}
    )
    principal = principal.model_copy(update=changes)
    async with rig() as r:
        with pytest.raises(ForbiddenError):
            await r.supervisor.run(request(), (), principal, budget=BUDGET)
        assert not r.server.calls and r.supervisor.occupied_slots == 0


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "phase", ["create", "inspect", "stage", "start", "poll", "collect", "remove"]
)
async def test_revocation_during_each_await_prevents_publication_but_allows_owned_cleanup(
    phase: str,
) -> None:
    policy: FakeSandboxPolicy | None = None

    async def revoke(op: str, req: httpx.Request, response: httpx.Response | None) -> None:
        if op == phase:
            assert policy is not None
            policy.replace_grants(policy_version="sandbox-demo-v1")

    async with rig(MockLifecycleScript(artifacts=(artifact(),)), after=revoke) as r:
        policy = r.policy
        result = await r.supervisor.run(request(), (), demo_principal(), budget=BUDGET)
        assert result.status == "FAILED" and result.error_code == ErrorCode.FORBIDDEN
        assert result.artifacts == () and result.stdout == ""
        assert r.supervisor.occupied_slots == r.server.live_resources == 0


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "kind",
    [
        "stdout",
        "stderr",
        "cpu",
        "memory",
        "pids",
        "polls",
        "artifact-size",
        "artifact-count",
        "artifact-scope",
        "nonzero",
        "sequence",
        "profile",
        "foreign-handle",
    ],
)
async def test_bad_observation_or_quota_never_publishes_artifacts(kind: str) -> None:
    sample = RuntimeSample(state="EXITED", exit_code=0)
    changes = {
        "stdout": {"stdout": "😀" * 5000},
        "stderr": {"stderr": "x" * 16_385},
        "cpu": {"cpu_seconds": 11.0},
        "memory": {"peak_memory_bytes": 268_435_457},
        "pids": {"peak_processes": 5},
        "nonzero": {"exit_code": 1},
        "polls": {"state": "RUNNING", "exit_code": None},
    }.get(kind, {})
    sample = RuntimeSample.model_validate(sample.model_dump() | changes)
    arts = (
        (artifact(),) * 5
        if kind == "artifact-count"
        else (artifact(tenant_id="B"),)
        if kind == "artifact-scope"
        else (artifact(),)
    )
    # Distinct names make the count test exercise count rather than duplicate paths.
    if kind == "artifact-count":
        arts = tuple(artifact(id=f"a{i}", path_ref=f"{i}.txt") for i in range(5))

    async def alter(
        op: str, req: httpx.Request, response: httpx.Response | None
    ) -> httpx.Response | None:
        if response is None:
            return None
        wire = response.json()
        if kind == "sequence" and op == "poll":
            wire["result"]["sequence"] = 2
        elif kind == "profile" and op == "inspect":
            wire["result"]["profile_checksum"] = "b" * 64
        elif kind == "foreign-handle" and op == "poll":
            wire["result"]["handle"]["resource_id"] = "f" * 32
        return httpx.Response(200, json=wire)

    async with rig(
        MockLifecycleScript(samples=(sample,), artifacts=arts),
        after=alter,
        config=RuntimeSupervisorConfig(max_polls=4, poll_interval_seconds=0.001),
    ) as r:
        req = (
            request(limits={"timeout_seconds": 0.5, "max_artifact_bytes": 1})
            if kind == "artifact-size"
            else request()
        )
        result = await r.supervisor.run(req, (), demo_principal(), budget=BUDGET)
        assert result.status == "FAILED" and result.artifacts == () and result.stdout == ""
        assert (
            result.cleanup_confirmed and r.supervisor.occupied_slots == r.server.live_resources == 0
        )


@pytest.mark.asyncio
async def test_task_budget_reserves_grace_and_cleanup_before_any_dispatch() -> None:
    async with rig() as r:
        with pytest.raises(BudgetExceededError):
            await r.supervisor.run(
                request(), (), demo_principal(), budget=RuntimeTaskBudget(remaining_seconds=0.6)
            )
        assert not r.server.calls and r.supervisor.occupied_slots == 0


@pytest.mark.asyncio
async def test_record_limit_and_completed_execution_ids_never_replay_or_evict() -> None:
    async with rig(config=RuntimeSupervisorConfig(max_records=1)) as r:
        assert (
            await r.supervisor.run(request(), (), demo_principal(), budget=BUDGET)
        ).status == "SUCCEEDED"
        with pytest.raises(InvalidInputError):
            await r.supervisor.run(request(), (), demo_principal(), budget=BUDGET)
        with pytest.raises(BudgetExceededError):
            await r.supervisor.run(request(execution_id="new"), (), demo_principal(), budget=BUDGET)
        assert r.server.calls["create"] == r.server.calls["start"] == 1


@pytest.mark.asyncio
async def test_foreign_cleanup_ownership_is_quarantined_without_destructive_calls() -> None:
    async def corrupt(
        op: str, req: httpx.Request, response: httpx.Response | None
    ) -> httpx.Response | None:
        if op == "reconcile":
            assert response is not None
            wire = response.json()
            wire["result"]["lease"]["ownership_token"] = "f" * 32
            return httpx.Response(200, json=wire)
        return None

    async with rig(after=corrupt) as r:
        result = await r.supervisor.run(request(), (), demo_principal(), budget=BUDGET)
        assert result.status == "QUARANTINED"
        assert r.server.calls["remove"] == r.server.calls["signal"] == 0


@pytest.mark.asyncio
async def test_running_slot_rejects_concurrent_dispatch_without_consuming_another_record() -> None:
    entered = asyncio.Event()

    async def block(op: str, req: httpx.Request, response: httpx.Response | None) -> None:
        if op == "poll":
            entered.set()
            await asyncio.Event().wait()

    async with rig(before=block) as r:
        running = asyncio.create_task(
            r.supervisor.run(request(), (), demo_principal(), budget=BUDGET)
        )
        await asyncio.wait_for(entered.wait(), 2)
        before = r.server.calls.copy()
        with pytest.raises(BudgetExceededError):
            await r.supervisor.run(
                request(execution_id="second"), (), demo_principal(), budget=BUDGET
            )
        assert r.server.calls == before
        running.cancel()
        with pytest.raises(asyncio.CancelledError):
            await running
        assert r.supervisor.occupied_slots == r.server.live_resources == 0


@pytest.mark.asyncio
async def test_two_slots_keep_distinct_resource_ownership_and_provenance() -> None:
    async with rig(config=RuntimeSupervisorConfig(max_concurrent_runs=2)) as r:
        results = await asyncio.gather(
            r.supervisor.run(request(), (), demo_principal(), budget=BUDGET),
            r.supervisor.run(request(execution_id="second"), (), demo_principal(), budget=BUDGET),
        )
        assert all(result.status == "SUCCEEDED" for result in results)
        assert results[0].plan_checksum != results[1].plan_checksum
        assert r.supervisor.occupied_slots == r.server.live_resources == 0
        assert r.server.calls["create"] == r.server.calls["start"] == 2


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "kind", ["aggregate-output", "cpu-regression", "duplicate-artifact-id", "case-collision"]
)
async def test_aggregate_stream_and_artifact_integrity_regressions(kind: str) -> None:
    samples = (
        RuntimeSample(state="RUNNING", stdout="x" * 9000, cpu_seconds=2.0),
        RuntimeSample(state="EXITED", exit_code=0, stdout="y" * 9000, cpu_seconds=2.0),
    )
    arts = (artifact(),)
    if kind == "cpu-regression":
        samples = (
            RuntimeSample(state="RUNNING", cpu_seconds=2.0),
            RuntimeSample(state="EXITED", exit_code=0, cpu_seconds=1.0),
        )
    elif kind in {"duplicate-artifact-id", "case-collision"}:
        samples = (RuntimeSample(state="EXITED", exit_code=0),)
        arts = (
            artifact(),
            artifact(
                id="second" if kind == "case-collision" else "artifact",
                path_ref="reports/A.txt" if kind == "case-collision" else "reports/b.txt",
            ),
        )
    async with rig(MockLifecycleScript(samples=samples, artifacts=arts)) as r:
        result = await r.supervisor.run(request(), (), demo_principal(), budget=BUDGET)
        assert result.status == "FAILED" and result.artifacts == () and result.stdout == ""
        assert result.error_code == (
            ErrorCode.BUDGET_EXCEEDED
            if kind == "aggregate-output"
            else ErrorCode.VERIFICATION_FAILED
        )
        assert r.supervisor.occupied_slots == r.server.live_resources == 0


@pytest.mark.asyncio
async def test_cancel_with_timed_out_cleanup_propagates_and_retains_quarantine() -> None:
    entered = asyncio.Event()

    async def block(op: str, req: httpx.Request, response: httpx.Response | None) -> None:
        if op == "remove":
            entered.set()
            await asyncio.Event().wait()

    async with rig(before=block) as r:
        running = asyncio.create_task(
            r.supervisor.run(request(), (), demo_principal(), budget=BUDGET)
        )
        await asyncio.wait_for(entered.wait(), 2)
        running.cancel()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(running, 2)
        assert r.supervisor.active_runs == 0 and r.supervisor.quarantined_runs == 1
        assert r.supervisor.occupied_slots == 1


@pytest.mark.asyncio
async def test_success_cannot_escape_original_deadline_during_cleanup() -> None:
    async def delay(op: str, req: httpx.Request, response: httpx.Response | None) -> None:
        if op == "remove":
            await asyncio.sleep(0.07)

    async with rig(after=delay) as r:
        result = await r.supervisor.run(
            request(limits={"timeout_seconds": 0.06}), (), demo_principal(), budget=BUDGET
        )
        assert result.status == "TIMED_OUT" and result.cleanup_confirmed
        assert (
            result.artifacts == () and r.supervisor.occupied_slots == r.server.live_resources == 0
        )
