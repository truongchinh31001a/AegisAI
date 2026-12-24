"""Local repository CAS, immutable task pins, bounded history and detached snapshots."""

import asyncio
from concurrent.futures import ThreadPoolExecutor

import pytest

from aegis.core.contracts import TaskState
from aegis.core.errors import BudgetExceededError, InvalidInputError, VerificationFailedError
from aegis.core.task_lifecycle import (
    LifecycleEvent,
    LifecycleLimits,
    TaskRecord,
    lifecycle_digest,
)
from apps.task_lifecycle_smoke import build_demo


def next_record(old: TaskRecord) -> TaskRecord:
    event = LifecycleEvent(
        sequence=2,
        previous=TaskState.QUEUED,
        state=TaskState.RUNNING,
        kind="STARTED",
        actor_hash=old.events[0].actor_hash,
    )
    return TaskRecord.model_validate(
        old.model_dump() | {"revision": 1, "state": "RUNNING", "events": (*old.events, event)}
    )


@pytest.mark.asyncio
async def test_two_threads_cannot_commit_same_expected_revision() -> None:
    c = build_demo()
    initial = await c.lifecycle.submit(c.manifest, c.principal)
    updated = next_record(initial)

    def write() -> str:
        try:
            asyncio.run(c.repository.compare_and_swap(updated, expected_revision=0))
            return "committed"
        except InvalidInputError:
            return "stale"

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: write(), range(2)))
    assert sorted(results) == ["committed", "stale"]
    assert (await c.repository.load(initial.key)).revision == 1


@pytest.mark.asyncio
async def test_mutating_submit_input_or_read_snapshot_cannot_change_retained_pins() -> None:
    c = build_demo()
    expected = lifecycle_digest(c.manifest)
    initial = await c.lifecycle.submit(c.manifest, c.principal)
    c.manifest.task.input["question"] = "caller-canary"
    initial.manifest.task.input["question"] = "returned-canary"
    saved = await c.repository.load(initial.key)
    assert saved is not None and saved.manifest_hash == expected
    assert "canary" not in saved.model_dump_json()
    saved.manifest.task.input["other"] = "detached"
    assert "detached" not in (await c.repository.load(initial.key)).model_dump_json()


@pytest.mark.parametrize("field", ["input", "budget", "prompt", "model", "snapshot", "config"])
@pytest.mark.asyncio
async def test_cas_cannot_repin_manifest_even_with_recomputed_hash(field: str) -> None:
    c = build_demo()
    initial = await c.lifecycle.submit(c.manifest, c.principal)
    payload = next_record(initial).model_dump()
    if field == "input":
        payload["manifest"]["task"]["input"]["question"] = "other"
    elif field == "budget":
        payload["manifest"]["task"]["budget"]["max_llm_calls"] = 5
    elif field == "prompt":
        payload["manifest"]["prompt"]["version"] = "v2"
    elif field == "model":
        payload["manifest"]["model"]["model"] = "other"
    elif field == "snapshot":
        payload["manifest"]["snapshot_checksum"] = "0" * 64
    else:
        payload["manifest"]["config_hash"] = "0" * 64
    from aegis.core.task_lifecycle import TaskManifest

    payload["manifest_hash"] = lifecycle_digest(TaskManifest.model_validate(payload["manifest"]))
    with pytest.raises(VerificationFailedError):
        await c.repository.compare_and_swap(TaskRecord.model_validate(payload), expected_revision=0)
    assert await c.repository.load(initial.key) == initial


@pytest.mark.asyncio
async def test_full_registry_keeps_terminal_records_and_rejects_duplicate_or_new_create() -> None:
    c = build_demo(limits=LifecycleLimits(max_records=1))
    initial = await c.lifecycle.submit(c.manifest, c.principal)
    with pytest.raises(InvalidInputError):
        await c.repository.create(initial)
    payload = initial.model_dump()
    payload["key"]["task_id"] = payload["manifest"]["task"]["task_id"] = "different"
    from aegis.core.task_lifecycle import TaskManifest

    payload["manifest_hash"] = lifecycle_digest(TaskManifest.model_validate(payload["manifest"]))
    with pytest.raises(BudgetExceededError):
        await c.repository.create(TaskRecord.model_validate(payload))
    assert await c.repository.load(initial.key) == initial


@pytest.mark.parametrize("revision", [True, -1, 64])
@pytest.mark.asyncio
async def test_store_rejects_bad_revision_without_write(revision: int) -> None:
    c = build_demo()
    initial = await c.lifecycle.submit(c.manifest, c.principal)
    with pytest.raises(InvalidInputError):
        await c.repository.compare_and_swap(next_record(initial), expected_revision=revision)
    assert await c.repository.load(initial.key) == initial
