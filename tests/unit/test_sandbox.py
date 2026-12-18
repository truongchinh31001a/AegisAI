"""SBX-01/03/05/06 fake subset: bounded orchestration, never OS isolation."""

import asyncio
import time
from collections.abc import Callable
from hashlib import sha256

import pytest

from aegis.core.contracts import Principal, Role
from aegis.core.errors import (
    AegisError,
    BudgetExceededError,
    ErrorCode,
    ForbiddenError,
    InvalidInputError,
    OperationTimeoutError,
    ProviderUnavailableError,
    VerificationFailedError,
)
from aegis.core.json import canonical_json
from aegis.core.mcp import MCPDataRef, MCPResolvedData, MCPToolPin
from aegis.core.sandbox import ExecutionSpec, SandboxExecutor, SandboxLimits
from aegis.sandbox.fake import FakeArtifact, FakeExecution, FakeSandboxConfig, FakeSandboxExecutor
from aegis.sandbox.policy import FakeSandboxGrant, FakeSandboxPolicy
from apps.sandbox_smoke import demo_policy, demo_principal, demo_spec


def spec(**changes: object) -> ExecutionSpec:
    return ExecutionSpec.model_validate(demo_spec().model_dump() | changes)


def grant() -> FakeSandboxGrant:
    return FakeSandboxGrant(
        tenant_id="A", user_id="synthetic-analyst", task_id="synthetic-task", snapshot_id="S1"
    )


def reference() -> MCPDataRef:
    payload = canonical_json({"synthetic": [1, 2, 3]}).encode()
    return MCPDataRef(
        tenant_id="A",
        snapshot_id="S1",
        tool_alias="bnpl.synthetic",
        call_id="call",
        request_hash="a" * 64,
        policy_version="sandbox-demo-v1",
        ref_id="a" * 32,
        checksum=sha256(payload).hexdigest(),
        size_bytes=len(payload),
        pin=MCPToolPin(
            server_id="synthetic",
            server_version="v1",
            tool_name="read",
            tool_version="v1",
            descriptor_hash="b" * 64,
        ),
    )


class Resolver:
    def __init__(self) -> None:
        self.calls = 0
        self.entered = asyncio.Event()
        self.release: asyncio.Event | None = None
        self.hook: Callable[[int], None] | None = None
        self.error: Exception | None = None
        self.corrupt = False
        self.wrong_reference = False

    async def resolve_data(
        self, ref: MCPDataRef, principal: Principal, *, timeout_seconds: float = 30.0
    ) -> MCPResolvedData:
        self.calls += 1
        self.entered.set()
        if self.release is not None:
            await self.release.wait()
        if self.hook:
            self.hook(self.calls)
        if self.error:
            raise self.error
        return MCPResolvedData(
            reference=ref.model_copy(update={"call_id": "forged"}) if self.wrong_reference else ref,
            data={"synthetic": [1, 2, 4] if self.corrupt else [1, 2, 3]},
        )


async def wait_for_dispatch(executor: FakeSandboxExecutor, count: int = 1) -> None:
    async with asyncio.timeout(2):
        while executor.dispatched_runs < count:
            await asyncio.sleep(0)


@pytest.mark.asyncio
async def test_success_provenance_and_reference_checks_without_execution() -> None:
    resolver = Resolver()
    executor = FakeSandboxExecutor(
        (
            FakeExecution(
                stdout="synthetic",
                artifacts=(FakeArtifact(path="reports/a.txt", content="fixture"),),
            ),
        ),
        policy=demo_policy(),
        resolver=resolver,
    )
    port: SandboxExecutor = executor
    result = await port.run(demo_spec(), (reference(),), demo_principal())
    assert result.status == "SUCCEEDED" and result.backend == "fake"
    assert result.stdout == "synthetic" and result.exit_code == 0
    assert resolver.calls == 2 and executor.active_runs == 0 and executor.dispatched_runs == 1
    artifact = result.artifacts[0]
    assert artifact.tenant_id == result.tenant_id and artifact.task_id == result.task_id
    assert artifact.checksum == sha256(b"fixture").hexdigest() and artifact.size_bytes == 7
    expected = canonical_json(
        {
            "spec": demo_spec().model_dump(mode="json"),
            "input_refs": [reference().model_dump(mode="json")],
        }
    ).encode()
    assert result.request_checksum == sha256(expected).hexdigest()
    assert "synthetic" not in executor.events[-1].model_dump_json().replace(
        "synthetic-execution", ""
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "code",
    [
        "while True: pass",
        "import os; os.fork()",
        "open('/host/secret').read()",
        "import socket; socket.create_connection(('example.invalid', 443))",
        "raise RuntimeError('DO NOT EXECUTE')",
        "this is invalid Python !@#",
    ],
)
async def test_submitted_code_is_opaque_inert_data(code: str) -> None:
    executor = FakeSandboxExecutor((FakeExecution(stdout="scripted"),), policy=demo_policy())
    result = await executor.run(spec(code=code), (), demo_principal())
    assert result.status == "SUCCEEDED" and result.stdout == "scripted"
    assert result.stderr == "" and result.artifacts == ()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "outcome,reason,exit_code",
    [
        ("nonzero_exit", "NONZERO_EXIT", 1),
        ("executor_error", "EXECUTOR_ERROR", None),
    ],
)
async def test_scripted_failures_discard_artifacts_and_release_slot(
    outcome: str, reason: str, exit_code: int | None
) -> None:
    step = FakeExecution.model_validate(
        {
            "outcome": outcome,
            "artifacts": [
                {"path": "not-published.txt", "content": "unverified"},
            ],
        }
    )
    executor = FakeSandboxExecutor((step, FakeExecution()), policy=demo_policy())
    result = await executor.run(demo_spec(), (), demo_principal())
    assert result.status == "FAILED" and result.reason == reason and result.exit_code == exit_code
    assert result.artifacts == () and result.error_code == ErrorCode.INTERNAL_ERROR
    assert executor.active_runs == 0 and executor.remaining_steps == 1
    assert (await executor.run(demo_spec(), (), demo_principal())).status == "SUCCEEDED"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "limits,step,reason",
    [
        ({"cpu_seconds": 1.0}, {"simulated_cpu_seconds": 1.1}, "CPU_LIMIT"),
        ({"memory_bytes": 100}, {"simulated_memory_bytes": 101}, "MEMORY_LIMIT"),
        ({"max_processes": 1}, {"simulated_processes": 2}, "PROCESS_LIMIT"),
        ({"max_stdout_bytes": 2}, {"stdout": "😀x"}, "STDOUT_LIMIT"),
        ({"max_stderr_bytes": 0}, {"stderr": "x"}, "STDERR_LIMIT"),
        (
            {"max_artifacts": 0},
            {"artifacts": [{"path": "a", "content": ""}]},
            "ARTIFACT_COUNT_LIMIT",
        ),
        (
            {"max_artifact_bytes": 1},
            {"artifacts": [{"path": "a", "content": "é"}]},
            "ARTIFACT_SIZE_LIMIT",
        ),
        (
            {"max_total_artifact_bytes": 3},
            {
                "artifacts": [
                    {"path": "a", "content": "aa"},
                    {"path": "b", "content": "bb"},
                ]
            },
            "ARTIFACT_SIZE_LIMIT",
        ),
    ],
)
async def test_each_scripted_quota_fails_closed(
    limits: dict[str, object], step: dict[str, object], reason: str
) -> None:
    executor = FakeSandboxExecutor((FakeExecution.model_validate(step),), policy=demo_policy())
    result = await executor.run(spec(limits=limits), (), demo_principal())
    assert result.status == "LIMIT_EXCEEDED" and result.reason == reason
    assert result.error_code == ErrorCode.BUDGET_EXCEEDED and result.artifacts == ()
    assert result.exit_code is None and executor.active_runs == 0
    assert result.output_truncated == (reason in {"STDOUT_LIMIT", "STDERR_LIMIT"})


@pytest.mark.asyncio
async def test_exact_quota_boundaries_succeed_and_utf8_output_is_never_split() -> None:
    limits = SandboxLimits(
        cpu_seconds=1.0,
        memory_bytes=1,
        max_processes=1,
        max_stdout_bytes=4,
        max_stderr_bytes=2,
        max_artifacts=1,
        max_artifact_bytes=2,
        max_total_artifact_bytes=2,
    )
    executor = FakeSandboxExecutor(
        (
            FakeExecution(
                stdout="😀",
                stderr="é",
                simulated_cpu_seconds=1.0,
                simulated_memory_bytes=1,
                simulated_processes=1,
                artifacts=(FakeArtifact(path="a", content="é"),),
            ),
            FakeExecution(stdout="a😀tail"),
        ),
        policy=demo_policy(),
    )
    result = await executor.run(spec(limits=limits), (), demo_principal())
    assert result.status == "SUCCEEDED" and result.artifacts[0].size_bytes == 2
    result = await executor.run(spec(limits=limits), (), demo_principal())
    assert result.status == "LIMIT_EXCEEDED" and result.stdout == "a"
    assert result.output_truncated and len(result.stdout.encode()) <= 4


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["code", "input"])
async def test_oversized_input_is_rejected_before_resolver_or_dispatch(kind: str) -> None:
    resolver = Resolver()
    executor = FakeSandboxExecutor((FakeExecution(),), policy=demo_policy(), resolver=resolver)
    request = (
        spec(code="é", limits={"max_code_bytes": 1})
        if kind == "code"
        else spec(limits={"max_input_bytes": 2})
    )
    result = await executor.run(request, (reference(),), demo_principal())
    assert result.reason == ("CODE_LIMIT" if kind == "code" else "INPUT_LIMIT")
    assert executor.dispatched_runs == resolver.calls == executor.active_runs == 0
    assert executor.remaining_steps == 1


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "kind", ["tenant", "user", "snapshot", "task", "policy", "scope", "viewer", "admin"]
)
async def test_policy_denial_never_resolves_or_dispatches(kind: str) -> None:
    principal = demo_principal()
    request = demo_spec()
    if kind in {"tenant", "user", "snapshot", "task"}:
        request = spec(**{f"{kind}_id": "other"})
    elif kind == "policy":
        principal = principal.model_copy(update={"policy_version": "stale"})
    elif kind == "scope":
        principal = principal.model_copy(update={"scopes": ()})
    else:
        principal = principal.model_copy(
            update={"roles": (Role.VIEWER if kind == "viewer" else Role.ADMIN,)}
        )
        if kind == "admin":
            request = spec(tenant_id="B")
    resolver = Resolver()
    executor = FakeSandboxExecutor((FakeExecution(),), policy=demo_policy(), resolver=resolver)
    with pytest.raises(ForbiddenError):
        await executor.run(request, (reference(),), principal)
    assert executor.dispatched_runs == resolver.calls == executor.active_runs == 0


@pytest.mark.asyncio
async def test_policy_has_no_default_grants_or_implicit_admin_bypass() -> None:
    policy = FakeSandboxPolicy(policy_version="sandbox-demo-v1")
    executor = FakeSandboxExecutor((FakeExecution(),), policy=policy)
    with pytest.raises(ForbiddenError):
        await executor.run(demo_spec(), (), demo_principal())


@pytest.mark.asyncio
@pytest.mark.parametrize("field", ["tenant_id", "snapshot_id", "policy_version"])
async def test_wrong_ref_scope_denied_before_body_read(field: str) -> None:
    resolver = Resolver()
    executor = FakeSandboxExecutor((FakeExecution(),), policy=demo_policy(), resolver=resolver)
    with pytest.raises(ForbiddenError):
        await executor.run(
            demo_spec(), (reference().model_copy(update={field: "other"}),), demo_principal()
        )
    assert resolver.calls == executor.dispatched_runs == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["duplicate", "too_many", "missing_resolver"])
async def test_invalid_ref_collection_or_missing_resolver_fails_safely(kind: str) -> None:
    refs = (reference(),) * (17 if kind == "too_many" else 2 if kind == "duplicate" else 1)
    executor = FakeSandboxExecutor(
        (FakeExecution(),),
        policy=demo_policy(),
        resolver=None if kind == "missing_resolver" else Resolver(),
    )
    with pytest.raises(InvalidInputError):
        await executor.run(demo_spec(), refs, demo_principal())
    assert executor.dispatched_runs == executor.active_runs == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["checksum", "metadata"])
async def test_corrupt_materialization_never_dispatches(kind: str) -> None:
    resolver = Resolver()
    resolver.corrupt = kind == "checksum"
    resolver.wrong_reference = kind == "metadata"
    executor = FakeSandboxExecutor((FakeExecution(),), policy=demo_policy(), resolver=resolver)
    with pytest.raises(VerificationFailedError):
        await executor.run(demo_spec(), (reference(),), demo_principal())
    assert executor.active_runs == executor.dispatched_runs == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("stage", ["resolution", "dispatch"])
async def test_deadline_covers_resolution_and_fake_delay_and_releases_slot(stage: str) -> None:
    resolver = Resolver()
    if stage == "resolution":
        resolver.release = asyncio.Event()
    executor = FakeSandboxExecutor(
        (FakeExecution(delay_seconds=1.0), FakeExecution()), policy=demo_policy(), resolver=resolver
    )
    result = await asyncio.wait_for(
        executor.run(spec(limits={"timeout_seconds": 0.02}), (reference(),), demo_principal()), 2
    )
    assert result.status == "TIMED_OUT" and result.reason == "DEADLINE"
    assert result.error_code == ErrorCode.TIMEOUT and result.artifacts == ()
    assert result.exit_code is None and executor.active_runs == 0
    assert executor.dispatched_runs == (stage == "dispatch")
    assert executor.events[-1].outcome == "TIMED_OUT"


@pytest.mark.asyncio
@pytest.mark.parametrize("stage", ["resolution", "dispatch", "publication"])
async def test_cancellation_propagates_and_cleans_up_without_retry(stage: str) -> None:
    resolver = Resolver()
    if stage == "resolution":
        resolver.release = asyncio.Event()
    elif stage == "publication":

        def block_second(call: int) -> None:
            if call == 1:
                resolver.release = asyncio.Event()
                resolver.entered.clear()

        resolver.hook = block_second
    executor = FakeSandboxExecutor(
        (FakeExecution(delay_seconds=1.0 if stage == "dispatch" else 0.0), FakeExecution()),
        policy=demo_policy(),
        resolver=resolver,
    )
    running = asyncio.create_task(executor.run(demo_spec(), (reference(),), demo_principal()))
    if stage == "dispatch":
        await wait_for_dispatch(executor)
    elif stage == "resolution":
        await asyncio.wait_for(resolver.entered.wait(), 2)
    else:
        async with asyncio.timeout(2):
            while resolver.calls < 2:
                await asyncio.sleep(0)
    running.cancel()
    with pytest.raises(asyncio.CancelledError):
        await running
    assert executor.active_runs == 0 and executor.events[-1].outcome == "CANCELLED"
    assert executor.dispatched_runs == (stage != "resolution")
    assert executor.remaining_steps == (2 if stage == "resolution" else 1)
    assert (await executor.run(demo_spec(), (), demo_principal())).status == "SUCCEEDED"


@pytest.mark.asyncio
@pytest.mark.parametrize("restore", [False, True])
async def test_grant_changes_across_awaits_deny_even_after_regrant(restore: bool) -> None:
    policy = demo_policy()
    resolver = Resolver()
    resolver.release = asyncio.Event()
    executor = FakeSandboxExecutor((FakeExecution(),), policy=policy, resolver=resolver)
    running = asyncio.create_task(executor.run(demo_spec(), (reference(),), demo_principal()))
    await asyncio.wait_for(resolver.entered.wait(), 2)
    policy.replace_grants(policy_version="sandbox-demo-v1")
    if restore:
        policy.replace_grants(policy_version="sandbox-demo-v1", grants=(grant(),))
    resolver.release.set()
    with pytest.raises(ForbiddenError):
        await running
    assert executor.active_runs == executor.dispatched_runs == 0


@pytest.mark.asyncio
async def test_original_input_ref_permission_is_rechecked_before_publication() -> None:
    resolver = Resolver()

    def revoke_second(call: int) -> None:
        if call == 2:
            raise ForbiddenError()

    resolver.hook = revoke_second
    executor = FakeSandboxExecutor(
        (FakeExecution(artifacts=(FakeArtifact(path="a", content="data"),)),),
        policy=demo_policy(),
        resolver=resolver,
    )
    with pytest.raises(ForbiddenError):
        await executor.run(demo_spec(), (reference(),), demo_principal())
    assert executor.active_runs == 0 and resolver.calls == 2 and executor.dispatched_runs == 1


@pytest.mark.asyncio
async def test_fail_fast_capacity_and_no_provenance_crosstalk() -> None:
    executor = FakeSandboxExecutor(
        (FakeExecution(delay_seconds=60.0), FakeExecution(stdout="second")), policy=demo_policy()
    )
    first = asyncio.create_task(executor.run(demo_spec(), (), demo_principal()))
    await wait_for_dispatch(executor)
    with pytest.raises(BudgetExceededError):
        await executor.run(spec(execution_id="second"), (), demo_principal())
    assert executor.dispatched_runs == 1 and executor.remaining_steps == 1
    first.cancel()
    with pytest.raises(asyncio.CancelledError):
        await first
    result = await executor.run(spec(execution_id="second"), (), demo_principal())
    assert result.execution_id == "second" and result.stdout == "second"
    assert executor.active_runs == 0


@pytest.mark.asyncio
async def test_two_concurrent_runs_are_isolated_and_events_bounded() -> None:
    executor = FakeSandboxExecutor(
        (FakeExecution(stdout="first"), FakeExecution(stdout="second")),
        policy=demo_policy(),
        config=FakeSandboxConfig(max_concurrent_runs=2, max_events=1),
    )
    results = await asyncio.gather(
        executor.run(demo_spec(), (), demo_principal()),
        executor.run(spec(execution_id="second"), (), demo_principal()),
    )
    assert [(r.execution_id, r.stdout) for r in results] == [
        ("synthetic-execution", "first"),
        ("second", "second"),
    ]
    assert results[0].request_checksum != results[1].request_checksum
    assert executor.active_runs == 0 and len(executor.events) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "error", [ForbiddenError(), OperationTimeoutError(), RuntimeError("secret-canary")]
)
async def test_resolver_errors_are_safe_and_cleanup_is_unconditional(error: Exception) -> None:
    resolver = Resolver()
    resolver.error = error
    executor = FakeSandboxExecutor((FakeExecution(),), policy=demo_policy(), resolver=resolver)
    if isinstance(error, AegisError):
        with pytest.raises(type(error)) as raised:
            await executor.run(demo_spec(), (reference(),), demo_principal())
        assert "secret-canary" not in str(raised.value)
    else:
        result = await executor.run(demo_spec(), (reference(),), demo_principal())
        assert result.status == "FAILED" and result.reason == "EXECUTOR_ERROR"
        assert "secret-canary" not in result.model_dump_json()
    assert executor.active_runs == executor.dispatched_runs == 0


@pytest.mark.asyncio
async def test_exhausted_script_is_typed_failure_without_automatic_replay() -> None:
    executor = FakeSandboxExecutor((), policy=demo_policy())
    with pytest.raises(ProviderUnavailableError):
        await executor.run(demo_spec(), (), demo_principal())
    assert executor.dispatched_runs == executor.active_runs == 0


@pytest.mark.asyncio
async def test_duplicate_artifacts_fail_verification() -> None:
    item = FakeArtifact(path="a.txt", content="fixture")
    executor = FakeSandboxExecutor((FakeExecution(artifacts=(item, item)),), policy=demo_policy())
    with pytest.raises(VerificationFailedError):
        await executor.run(demo_spec(), (), demo_principal())
    assert executor.active_runs == 0


@pytest.mark.parametrize("kind", ["entries", "bytes", "unicode", "forged"])
def test_script_boundary_revalidates_and_limits_trusted_fixtures(kind: str) -> None:
    steps = (FakeExecution(),) * 33
    config = FakeSandboxConfig()
    if kind == "bytes":
        steps = (FakeExecution(stdout="é"),)
        config = FakeSandboxConfig(max_script_bytes=1)
    elif kind == "unicode":
        steps = (FakeExecution().model_copy(update={"stdout": "\ud800"}),)
    elif kind == "forged":
        steps = (FakeExecution().model_copy(update={"simulated_processes": -1}),)
    with pytest.raises(InvalidInputError):
        FakeSandboxExecutor(steps, policy=demo_policy(), config=config)


@pytest.mark.asyncio
async def test_forged_request_and_invalid_unicode_are_safe_input_errors() -> None:
    executor = FakeSandboxExecutor((FakeExecution(),), policy=demo_policy())
    for request in (
        demo_spec().model_copy(update={"tenant_id": ""}),
        demo_spec().model_copy(update={"code": "\ud800"}),
    ):
        with pytest.raises(InvalidInputError):
            await executor.run(request, (), demo_principal())
    assert executor.active_runs == executor.dispatched_runs == 0


@pytest.mark.asyncio
async def test_deadline_is_checked_even_if_injected_resolver_blocks_event_loop() -> None:
    resolver = Resolver()
    resolver.hook = lambda call: time.sleep(0.02)
    executor = FakeSandboxExecutor((FakeExecution(),), policy=demo_policy(), resolver=resolver)
    result = await executor.run(
        spec(limits={"timeout_seconds": 0.01}), (reference(),), demo_principal()
    )
    assert result.status == "TIMED_OUT" and result.artifacts == ()
    assert executor.active_runs == 0


@pytest.mark.asyncio
async def test_revocation_during_scripted_delay_prevents_publication() -> None:
    policy = demo_policy()
    executor = FakeSandboxExecutor((FakeExecution(delay_seconds=0.02),), policy=policy)
    running = asyncio.create_task(executor.run(demo_spec(), (), demo_principal()))
    await wait_for_dispatch(executor)
    policy.replace_grants(policy_version="sandbox-demo-v1")
    with pytest.raises(ForbiddenError):
        await running
    assert executor.active_runs == 0 and executor.dispatched_runs == 1


@pytest.mark.asyncio
async def test_case_colliding_artifacts_cannot_publish_portable_names() -> None:
    executor = FakeSandboxExecutor(
        (
            FakeExecution(
                artifacts=(
                    FakeArtifact(path="A.txt", content="a"),
                    FakeArtifact(path="a.txt", content="b"),
                )
            ),
        ),
        policy=demo_policy(),
    )
    with pytest.raises(VerificationFailedError):
        await executor.run(demo_spec(), (), demo_principal())
    assert executor.active_runs == 0


def test_grant_configuration_is_validated_without_changing_existing_policy() -> None:
    policy = demo_policy()
    for grants in ((grant(),) * 257, (grant().model_copy(update={"tenant_id": ""}),)):
        with pytest.raises(InvalidInputError):
            policy.replace_grants(policy_version="sandbox-demo-v1", grants=grants)
    assert policy.authorize(demo_spec(), demo_principal()).revision == 0
