"""HAR-01/07/08 offline foundation: authorized CAS metadata and verifier-gated success."""

import asyncio
from time import sleep

import pytest

from aegis.core.contracts import Principal, Role, TaskState
from aegis.core.errors import (
    BudgetExceededError,
    ForbiddenError,
    InvalidInputError,
    OperationTimeoutError,
    ProviderUnavailableError,
    VerificationFailedError,
)
from aegis.core.task_lifecycle import (
    LifecycleCommand,
    LifecycleLimits,
    LifecycleVerification,
    TaskManifest,
    TaskRecord,
)
from apps.task_lifecycle_smoke import LifecycleDemo, build_demo, run_smoke


async def prepared(c: LifecycleDemo, *, verifying: bool = True) -> TaskRecord:
    record = await c.lifecycle.submit(c.manifest, c.principal)
    for kind in ("STARTED", "VERIFYING") if verifying else ("STARTED",):
        record = await c.lifecycle.advance(
            record.key.task_id,
            LifecycleCommand.model_validate({"kind": kind, "expected_revision": record.revision}),
            c.principal,
        )
    return record


@pytest.mark.parametrize(
    "candidate,state,kind",
    [
        ("good", "SUCCEEDED", "VERIFIED"),
        ("wrong", "FAILED", "VERIFICATION_FAILED"),
        ("missing", "PARTIAL", "INCOMPLETE"),
        ("self_verified", "FAILED", "VERIFICATION_FAILED"),
    ],
)
@pytest.mark.asyncio
async def test_actual_p601_verifier_controls_completion(
    candidate: str, state: str, kind: str
) -> None:
    c = build_demo()
    old = await prepared(c)
    data = c.reference.expected.model_dump(mode="json")
    if candidate == "wrong":
        data["summary"]["groups"][0]["amount_minor"] += 1
    elif candidate == "missing":
        data["summary"].update(status="unavailable", groups=[], missing_fields=["amount_minor"])
    elif candidate == "self_verified":
        data["verified"] = True
    record = await c.lifecycle.complete(old.key.task_id, old.revision, data, c.principal)
    assert record.state == state and record.events[-1].kind == kind and record.revision == 3
    assert record.manifest == old.manifest and record.manifest_hash == old.manifest_hash
    assert (record.result is not None) == (state == "SUCCEEDED")
    assert await c.lifecycle.read(old.key.task_id, c.principal) == record
    assert TaskRecord.model_validate_json(record.model_dump_json()) == record


@pytest.mark.parametrize(
    "kind,state,error",
    [
        ("STOPPED", "PARTIAL", None),
        ("FAILED", "FAILED", "INTERNAL_ERROR"),
        ("CANCELLED", "CANCELLED", None),
        ("BUDGET_EXCEEDED", "BUDGET_EXCEEDED", None),
    ],
)
@pytest.mark.asyncio
async def test_explicit_safe_terminal_commands_never_publish_candidates(
    kind: str, state: str, error: str | None
) -> None:
    c = build_demo()
    old = await prepared(c, verifying=False)
    record = await c.lifecycle.advance(
        old.key.task_id,
        LifecycleCommand.model_validate(
            {"kind": kind, "error_code": error, "expected_revision": old.revision}
        ),
        c.principal,
    )
    assert record.state == state and record.result is None and record.verification is None
    with pytest.raises(InvalidInputError):
        await c.lifecycle.advance(
            old.key.task_id,
            LifecycleCommand(kind="STARTED", expected_revision=record.revision),
            c.principal,
        )
    assert await c.lifecycle.read(old.key.task_id, c.principal) == record


@pytest.mark.parametrize("change", ["tenant", "user", "viewer", "admin", "version", "scope"])
@pytest.mark.asyncio
async def test_denial_happens_before_storage_read_or_verifier(
    monkeypatch: pytest.MonkeyPatch,
    change: str,
) -> None:
    c = build_demo()
    await prepared(c)
    updates = {
        "tenant": {"tenant_id": "B"},
        "user": {"user_id": "other"},
        "viewer": {"roles": (Role.VIEWER,)},
        "admin": {"roles": (Role.ADMIN,)},
        "version": {"policy_version": "other"},
        "scope": {"scopes": ()},
    }[change]
    principal = Principal.model_validate(c.principal.model_dump() | updates)

    async def never(*args: object) -> TaskRecord:
        pytest.fail("denied identity reached repository")

    monkeypatch.setattr(c.repository, "load", never)
    with pytest.raises(ForbiddenError):
        await c.lifecycle.read(c.manifest.task.task_id, principal)


@pytest.mark.asyncio
async def test_missing_complete_scope_does_not_invoke_verifier(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    c = build_demo()
    old = await prepared(c)
    principal = c.principal.model_copy(
        update={"scopes": tuple(s for s in c.principal.scopes if s != "task:complete")}
    )

    async def never(*args: object) -> LifecycleVerification:
        pytest.fail("denied completion reached verifier")

    monkeypatch.setattr(c.verifier, "verify", never)
    with pytest.raises(ForbiddenError):
        await c.lifecycle.complete(old.key.task_id, old.revision, {}, principal)
    assert await c.repository.load(old.key) == old


@pytest.mark.parametrize(
    "field",
    [
        "manifest_hash",
        "principal_hash",
        "candidate_hash",
        "verifier_version",
        "reference_hash",
        "revision",
    ],
)
@pytest.mark.asyncio
async def test_foreign_or_stale_completion_ticket_cannot_commit(
    monkeypatch: pytest.MonkeyPatch,
    field: str,
) -> None:
    c = build_demo()
    old = await prepared(c)
    original = c.verifier.verify

    async def verify(*args: object) -> LifecycleVerification:
        proof = await original(*args)
        return proof.model_copy(
            update={
                field: 1
                if field == "revision"
                else "other"
                if field == "verifier_version"
                else "0" * 64
            }
        )

    monkeypatch.setattr(c.verifier, "verify", verify)
    with pytest.raises(VerificationFailedError):
        await c.lifecycle.complete(
            old.key.task_id, old.revision, c.reference.expected.model_dump(mode="json"), c.principal
        )
    assert await c.repository.load(old.key) == old


@pytest.mark.asyncio
async def test_cancel_committed_during_verification_wins_over_late_success(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    c = build_demo()
    old = await prepared(c)
    entered, release = asyncio.Event(), asyncio.Event()
    original = c.verifier.verify

    async def verify(*args: object) -> LifecycleVerification:
        entered.set()
        await release.wait()
        return await original(*args)

    monkeypatch.setattr(c.verifier, "verify", verify)
    task = asyncio.create_task(
        c.lifecycle.complete(
            old.key.task_id, old.revision, c.reference.expected.model_dump(mode="json"), c.principal
        )
    )
    await entered.wait()
    cancelled = await c.lifecycle.advance(
        old.key.task_id,
        LifecycleCommand(kind="CANCELLED", expected_revision=old.revision),
        c.principal,
    )
    release.set()
    with pytest.raises(InvalidInputError):
        await task
    assert cancelled.state == TaskState.CANCELLED and cancelled.result is None
    assert await c.repository.load(old.key) == cancelled


@pytest.mark.asyncio
async def test_two_completions_cannot_both_win_same_revision(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    c = build_demo()
    old = await prepared(c)
    ready, release = asyncio.Event(), asyncio.Event()
    original = c.verifier.verify
    count = 0

    async def verify(*args: object) -> LifecycleVerification:
        nonlocal count
        count += 1
        if count == 2:
            ready.set()
        await release.wait()
        return await original(*args)

    monkeypatch.setattr(c.verifier, "verify", verify)
    calls = [
        asyncio.create_task(
            c.lifecycle.complete(
                old.key.task_id,
                old.revision,
                c.reference.expected.model_dump(mode="json"),
                c.principal,
            )
        )
        for _ in range(2)
    ]
    await ready.wait()
    release.set()
    results = await asyncio.gather(*calls, return_exceptions=True)
    assert sum(isinstance(r, TaskRecord) for r in results) == 1
    assert sum(isinstance(r, InvalidInputError) for r in results) == 1
    saved = await c.repository.load(old.key)
    assert saved.state == TaskState.SUCCEEDED and saved.revision == 3 and len(saved.events) == 4


@pytest.mark.parametrize("phase", ["before_commit", "on_read"])
@pytest.mark.asyncio
async def test_source_revoke_prevents_commit_or_saved_result_publication(
    monkeypatch: pytest.MonkeyPatch,
    phase: str,
) -> None:
    c = build_demo()
    old = await prepared(c)
    if phase == "before_commit":
        original = c.verifier.verify

        async def verify(*args: object) -> LifecycleVerification:
            proof = await original(*args)
            c.source.revoke()
            return proof

        monkeypatch.setattr(c.verifier, "verify", verify)
        with pytest.raises(ForbiddenError):
            await c.lifecycle.complete(
                old.key.task_id,
                old.revision,
                c.reference.expected.model_dump(mode="json"),
                c.principal,
            )
        assert await c.repository.load(old.key) == old
    else:
        saved = await c.lifecycle.complete(
            old.key.task_id, old.revision, c.reference.expected.model_dump(mode="json"), c.principal
        )
        c.source.revoke()
        with pytest.raises(ForbiddenError):
            await c.lifecycle.read(old.key.task_id, c.principal)
        assert await c.repository.load(old.key) == saved  # Metadata facts are not rolled back.


@pytest.mark.parametrize("mode", ["timeout", "suppress", "no_yield", "cancel"])
@pytest.mark.asyncio
async def test_verifier_timeout_cancel_and_late_reply_never_publish_success(
    monkeypatch: pytest.MonkeyPatch,
    mode: str,
) -> None:
    c = build_demo(limits=LifecycleLimits(operation_timeout_seconds=0.05))
    old = await prepared(c)
    entered = asyncio.Event()
    original = c.verifier.verify

    async def verify(*args: object) -> LifecycleVerification:
        entered.set()
        if mode == "no_yield":
            sleep(0.08)
        else:
            try:
                await asyncio.sleep(1)
            except asyncio.CancelledError:
                if mode != "suppress":
                    raise
        return await original(*args)

    monkeypatch.setattr(c.verifier, "verify", verify)
    task = asyncio.create_task(
        c.lifecycle.complete(
            old.key.task_id, old.revision, c.reference.expected.model_dump(mode="json"), c.principal
        )
    )
    await entered.wait()
    if mode == "cancel":
        task.cancel()
    with pytest.raises(asyncio.CancelledError if mode == "cancel" else OperationTimeoutError):
        await task
    assert await c.repository.load(old.key) == old


@pytest.mark.parametrize("port", ["load", "compare_and_swap"])
@pytest.mark.parametrize("after_commit", [False, True])
@pytest.mark.asyncio
async def test_storage_failures_are_safe_without_retries_or_inferred_rollback(
    monkeypatch: pytest.MonkeyPatch,
    port: str,
    after_commit: bool,
) -> None:
    c = build_demo()
    old = await prepared(c, verifying=False)
    original = getattr(c.repository, port)
    calls = 0

    async def fail(*args: object, **kwargs: object) -> TaskRecord:
        nonlocal calls
        calls += 1
        if after_commit:
            await original(*args, **kwargs)
        raise RuntimeError("private-storage-canary")

    with monkeypatch.context() as patch:
        patch.setattr(c.repository, port, fail)
        with pytest.raises(ProviderUnavailableError) as exc:
            await c.lifecycle.advance(
                old.key.task_id,
                LifecycleCommand(kind="CANCELLED", expected_revision=old.revision),
                c.principal,
            )
        assert "canary" not in str(exc.value)
    saved = await c.repository.load(old.key)
    assert calls == 1
    assert saved.state == (
        TaskState.CANCELLED if after_commit and port == "compare_and_swap" else old.state
    )


@pytest.mark.asyncio
async def test_bounded_history_reserves_space_for_cancel_terminal_event() -> None:
    c = build_demo(limits=LifecycleLimits(max_events=2))
    old = await c.lifecycle.submit(c.manifest, c.principal)
    with pytest.raises(BudgetExceededError):
        await c.lifecycle.advance(
            old.key.task_id, LifecycleCommand(kind="STARTED", expected_revision=0), c.principal
        )
    cancelled = await c.lifecycle.advance(
        old.key.task_id, LifecycleCommand(kind="CANCELLED", expected_revision=0), c.principal
    )
    assert cancelled.state == TaskState.CANCELLED and len(cancelled.events) == 2


@pytest.mark.asyncio
async def test_manifest_size_and_owner_mismatch_fail_before_create(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    c = build_demo(limits=LifecycleLimits(max_manifest_chars=1))

    async def never(*args: object) -> TaskRecord:
        pytest.fail("invalid submit reached storage")

    monkeypatch.setattr(c.repository, "create", never)
    with pytest.raises(BudgetExceededError):
        await c.lifecycle.submit(c.manifest, c.principal)
    foreign = TaskManifest.model_validate(
        c.manifest.model_dump() | {"task": c.manifest.task.model_dump() | {"tenant_id": "B"}}
    )
    with pytest.raises(ForbiddenError):
        await c.lifecycle.submit(foreign, c.principal)


@pytest.mark.asyncio
async def test_smoke_reports_only_metadata_subset_and_pending_real_gates() -> None:
    result = await run_smoke()
    assert result["state"] == "SUCCEEDED" and result["revision"] == 3
    assert result["states"] == ["QUEUED", "RUNNING", "VERIFYING", "SUCCEEDED"]
    assert result["provider_calls"] == result["tool_calls"] == result["runtime_executions"] == 0
    assert (
        result["full_G5"]
        == result["worker_lease_checkpoint_recovery"]
        == result["retry_approval"]
        == "PENDING"
    )


@pytest.mark.parametrize("port", ["load", "compare_and_swap"])
@pytest.mark.parametrize("error", [RuntimeError, ForbiddenError])
@pytest.mark.asyncio
async def test_storage_error_cannot_mask_cancel_even_after_metadata_commit(
    monkeypatch: pytest.MonkeyPatch,
    port: str,
    error: type[Exception],
) -> None:
    c = build_demo()
    old = await prepared(c, verifying=False)
    original = getattr(c.repository, port)

    async def cancelled(*args: object, **kwargs: object) -> TaskRecord:
        await original(*args, **kwargs)
        task = asyncio.current_task()
        assert task is not None
        task.cancel()
        raise error()

    with monkeypatch.context() as patch:
        patch.setattr(c.repository, port, cancelled)
        with pytest.raises(asyncio.CancelledError):
            await asyncio.create_task(
                c.lifecycle.advance(
                    old.key.task_id,
                    LifecycleCommand(kind="CANCELLED", expected_revision=old.revision),
                    c.principal,
                )
            )
    saved = await c.repository.load(old.key)
    assert saved.state == (TaskState.CANCELLED if port == "compare_and_swap" else old.state)


@pytest.mark.parametrize("payload", [{"bad": float("nan")}, {"bad": "\ud800"}, []])
@pytest.mark.asyncio
async def test_non_json_candidate_is_rejected_before_verifier(
    monkeypatch: pytest.MonkeyPatch,
    payload: object,
) -> None:
    c = build_demo()
    old = await prepared(c)

    async def never(*args: object) -> LifecycleVerification:
        pytest.fail("invalid candidate reached verifier")

    monkeypatch.setattr(c.verifier, "verify", never)
    with pytest.raises(InvalidInputError):
        await c.lifecycle.complete(old.key.task_id, old.revision, payload, c.principal)
    assert await c.repository.load(old.key) == old


@pytest.mark.parametrize("corruption", ["key", "content"])
@pytest.mark.asyncio
async def test_corrupt_or_misrouted_repository_snapshot_never_reaches_caller(
    corruption: str,
) -> None:
    c = build_demo()
    old = await c.lifecycle.submit(c.manifest, c.principal)
    payload = old.model_dump()
    if corruption == "key":
        from aegis.core.task_lifecycle import lifecycle_digest

        payload["key"]["tenant_id"] = payload["manifest"]["task"]["tenant_id"] = "B"
        payload["manifest_hash"] = lifecycle_digest(
            TaskManifest.model_validate(payload["manifest"])
        )
    else:
        payload["manifest"]["task"]["input"]["question"] = "private-corruption-canary"
    c.repository._records[old.key] = TaskRecord.model_construct(**payload)
    with pytest.raises(VerificationFailedError) as exc:
        await c.lifecycle.read(old.key.task_id, c.principal)
    assert "canary" not in str(exc.value)


@pytest.mark.asyncio
async def test_revocation_after_cas_withholds_reply_without_rolling_back_metadata(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    c = build_demo()
    old = await prepared(c, verifying=False)
    original = c.repository.compare_and_swap

    async def commit(*args: object, **kwargs: object) -> TaskRecord:
        saved = await original(*args, **kwargs)
        c.policy.revoke()
        return saved

    monkeypatch.setattr(c.repository, "compare_and_swap", commit)
    with pytest.raises(ForbiddenError):
        await c.lifecycle.advance(
            old.key.task_id,
            LifecycleCommand(kind="CANCELLED", expected_revision=old.revision),
            c.principal,
        )
    saved = await c.repository.load(old.key)
    assert saved.state == TaskState.CANCELLED and saved.revision == old.revision + 1


@pytest.mark.asyncio
async def test_returned_verified_result_is_detached_and_saved_read_is_freshly_verified() -> None:
    c = build_demo()
    old = await prepared(c)
    result = await c.lifecycle.complete(
        old.key.task_id, old.revision, c.reference.expected.model_dump(mode="json"), c.principal
    )
    result.result["summary"]["groups"][0]["amount_minor"] = 0
    saved = await c.lifecycle.read(old.key.task_id, c.principal)
    assert saved.result["summary"]["groups"][0]["amount_minor"] == 60000
