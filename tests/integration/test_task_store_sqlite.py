"""Local durable metadata/CAS evidence, never worker execution or real recovery."""

import asyncio
import json
import os
import sqlite3
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from time import sleep

import pytest

from aegis.core.contracts import TaskState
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
    LifecycleEvent,
    LifecycleLimits,
    TaskManifest,
    TaskRecord,
    lifecycle_digest,
)
from aegis.harness.task_lifecycle import TaskLifecycle
from apps.adapters.task_store_sqlite import SQLiteTaskRepository
from apps.task_lifecycle_smoke import build_demo
from apps.task_store_smoke import run_smoke


@pytest.fixture
def initial() -> TaskRecord:
    demo = build_demo()
    return asyncio.run(demo.lifecycle.submit(demo.manifest, demo.principal))


def started(old: TaskRecord) -> TaskRecord:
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


def repin(initial: TaskRecord, **key_changes: str) -> TaskRecord:
    payload = initial.model_dump()
    payload["key"].update(key_changes)
    payload["manifest"]["task"].update(key_changes)
    payload["manifest_hash"] = lifecycle_digest(TaskManifest.model_validate(payload["manifest"]))
    return TaskRecord.model_validate(payload)


def alter(path: Path, sql: str, values: tuple[object, ...] = ()) -> None:
    with sqlite3.connect(path) as connection:
        connection.execute(sql, values)


@pytest.mark.asyncio
async def test_explicit_reopen_retains_exact_detached_records(
    tmp_path: Path, initial: TaskRecord
) -> None:
    path = tmp_path / "tasks.sqlite"
    repo = SQLiteTaskRepository(path, create=True)
    saved = await repo.create(initial)
    store_id = repo.store_id
    saved.manifest.task.input["canary"] = "caller-only"
    repo.close()
    reopened = SQLiteTaskRepository(path, expected_store_id=store_id)
    loaded = await reopened.load(initial.key)
    assert loaded == initial
    loaded.manifest.task.input["canary"] = "read-only"
    assert await reopened.load(initial.key) == initial
    assert await reopened.load(initial.key.model_copy(update={"tenant_id": "foreign"})) is None
    reopened.close()


@pytest.mark.parametrize("case", ["missing", "existing", "wrong_id", "wrong_limits", "empty"])
def test_provision_and_reopen_fail_closed(tmp_path: Path, case: str) -> None:
    path = tmp_path / "tasks.sqlite"
    if case == "missing":
        with pytest.raises(ProviderUnavailableError):
            SQLiteTaskRepository(path, expected_store_id="0" * 32)
        assert not path.exists()
        return
    if case == "empty":
        path.touch()
        with pytest.raises(VerificationFailedError):
            SQLiteTaskRepository(path, expected_store_id="0" * 32)
        assert path.stat().st_size == 0
        return
    repo = SQLiteTaskRepository(path, create=True)
    before = path.read_bytes()
    with pytest.raises((ProviderUnavailableError, VerificationFailedError)):
        if case == "existing":
            SQLiteTaskRepository(path, create=True)
        else:
            SQLiteTaskRepository(
                path,
                expected_store_id="0" * 32 if case == "wrong_id" else repo.store_id,
                limits=LifecycleLimits(max_records=1) if case == "wrong_limits" else None,
            )
    assert path.read_bytes() == before
    repo.close()


@pytest.mark.parametrize(
    "kwargs",
    [
        {},
        {"create": True, "expected_store_id": "0" * 32},
        {"create": 1},
        {"expected_store_id": "invalid"},
        {"create": True, "wait_ms": True},
        {"create": True, "wait_ms": -1},
        {"create": True, "wait_ms": 1001},
    ],
)
def test_invalid_configuration_does_not_create_file(
    tmp_path: Path, kwargs: dict[str, object]
) -> None:
    path = tmp_path / "tasks.sqlite"
    with pytest.raises(InvalidInputError):
        SQLiteTaskRepository(path, **kwargs)
    assert not path.exists()


@pytest.mark.parametrize(
    "field", ["input", "budget", "prompt", "model", "snapshot", "config", "history"]
)
@pytest.mark.asyncio
async def test_durable_cas_preserves_pins_and_history(
    tmp_path: Path,
    initial: TaskRecord,
    field: str,
) -> None:
    repo = SQLiteTaskRepository(tmp_path / "tasks.sqlite", create=True)
    await repo.create(initial)
    payload = started(initial).model_dump()
    if field == "history":
        payload["events"][0]["actor_hash"] = "0" * 64
    elif field == "input":
        payload["manifest"]["task"]["input"]["question"] = "changed"
    elif field == "budget":
        payload["manifest"]["task"]["budget"]["max_llm_calls"] = 1
    elif field == "prompt":
        payload["manifest"]["prompt"]["version"] = "v2"
    elif field == "model":
        payload["manifest"]["model"]["revision"] = "v2"
    else:
        payload["manifest"]["snapshot_checksum" if field == "snapshot" else "config_hash"] = (
            "0" * 64
        )
    payload["manifest_hash"] = lifecycle_digest(TaskManifest.model_validate(payload["manifest"]))
    with pytest.raises(VerificationFailedError):
        await repo.compare_and_swap(TaskRecord.model_validate(payload), expected_revision=0)
    assert await repo.load(initial.key) == initial


@pytest.mark.parametrize("revision", [True, -1, 64, 1])
@pytest.mark.asyncio
async def test_bad_or_stale_revisions_do_not_write(
    tmp_path: Path, initial: TaskRecord, revision: int
) -> None:
    repo = SQLiteTaskRepository(tmp_path / "tasks.sqlite", create=True)
    await repo.create(initial)
    with pytest.raises(InvalidInputError):
        await repo.compare_and_swap(started(initial), expected_revision=revision)
    assert await repo.load(initial.key) == initial


@pytest.mark.asyncio
async def test_capacity_and_terminal_slot_survive_reopen(
    tmp_path: Path, initial: TaskRecord
) -> None:
    path = tmp_path / "tasks.sqlite"
    limits = LifecycleLimits(max_records=1, max_events=2)
    repo = SQLiteTaskRepository(path, limits=limits, create=True)
    await repo.create(initial)
    with pytest.raises(InvalidInputError):
        await repo.create(initial)
    with pytest.raises(BudgetExceededError):
        await repo.compare_and_swap(started(initial), expected_revision=0)
    event = LifecycleEvent(
        sequence=2,
        previous=TaskState.QUEUED,
        state=TaskState.CANCELLED,
        kind="CANCELLED",
        actor_hash=initial.events[0].actor_hash,
    )
    terminal = TaskRecord.model_validate(
        initial.model_dump()
        | {
            "revision": 1,
            "state": "CANCELLED",
            "events": (*initial.events, event),
        }
    )
    await repo.compare_and_swap(terminal, expected_revision=0)
    reopened = SQLiteTaskRepository(path, limits=limits, expected_store_id=repo.store_id)
    with pytest.raises(BudgetExceededError):
        await reopened.create(repin(initial, task_id="new-task"))
    assert await reopened.load(initial.key) == terminal


@pytest.mark.parametrize(
    "change",
    [
        "payload",
        "checksum",
        "row_key",
        "row_revision",
        "version",
        "limits",
        "extra_table",
        "trigger",
        "oversize",
        "duplicate_json",
        "history",
    ],
)
@pytest.mark.asyncio
async def test_corruption_blocks_reads_and_writes_without_repair(
    tmp_path: Path,
    initial: TaskRecord,
    change: str,
) -> None:
    path = tmp_path / "tasks.sqlite"
    repo = SQLiteTaskRepository(path, create=True)
    await repo.create(initial)
    if change == "payload":
        alter(path, "UPDATE task_records SET payload=?", ("secret-canary-invalid-json",))
    elif change == "checksum":
        alter(path, "UPDATE task_records SET checksum=?", ("0" * 64,))
    elif change == "row_key":
        alter(path, "UPDATE task_records SET tenant_id='foreign'")
    elif change == "row_revision":
        alter(path, "UPDATE task_records SET revision=1")
    elif change == "version":
        alter(path, "UPDATE task_meta SET version='future-version'")
    elif change == "limits":
        alter(path, "UPDATE task_meta SET limits_json='{}'")
    elif change == "extra_table":
        alter(path, "CREATE TABLE unexpected (id INTEGER)")
    elif change == "trigger":
        alter(
            path,
            "CREATE TRIGGER unsafe AFTER INSERT ON task_records "
            "BEGIN DELETE FROM task_records; END",
        )
    elif change == "oversize":
        alter(path, "UPDATE task_records SET payload=?", ("x" * (repo._payload_cap + 1),))
    elif change == "duplicate_json":
        alter(path, "UPDATE task_records SET payload=?", ('{"key":{},"key":{}}',))
    else:
        payload = initial.model_dump(mode="json")
        payload["events"][0]["sequence"] = 2
        alter(path, "UPDATE task_records SET payload=?", (json.dumps(payload),))
    before = path.read_bytes()
    with pytest.raises(VerificationFailedError) as error:
        await repo.load(initial.key)
    assert "secret-canary" not in str(error.value)
    with pytest.raises(ProviderUnavailableError):
        await repo.create(repin(initial, task_id="other"))
    with pytest.raises(VerificationFailedError):
        SQLiteTaskRepository(path, expected_store_id=repo.store_id)
    assert path.read_bytes() == before


@pytest.mark.asyncio
async def test_scoped_composite_keys_do_not_alias(tmp_path: Path, initial: TaskRecord) -> None:
    path = tmp_path / "tasks.sqlite"
    repo = SQLiteTaskRepository(path, create=True)
    records = [initial, repin(initial, tenant_id="B"), repin(initial, user_id="another")]
    for record in records:
        await repo.create(record)
    await repo.compare_and_swap(started(records[1]), expected_revision=0)
    assert await repo.load(records[0].key) == records[0]
    assert (await repo.load(records[1].key)).revision == 1
    assert await repo.load(records[2].key) == records[2]


_CHILD = """
import asyncio, json, os, sqlite3, sys
from pathlib import Path
from aegis.core.errors import BudgetExceededError, InvalidInputError
from aegis.core.task_lifecycle import TaskRecord
from apps.adapters.task_store_sqlite import SQLiteTaskRepository
path, store_id, mode = sys.argv[1:]
record = TaskRecord.model_validate_json(sys.stdin.read())
repo = SQLiteTaskRepository(Path(path), expected_store_id=store_id, wait_ms=1000)
if mode in {"before", "after"}:
    def crash(connection):
        if mode == "after":
            connection.execute("COMMIT")
        os._exit(23)
    repo._commit = crash
try:
    if mode == "create":
        asyncio.run(repo.create(record))
    else:
        asyncio.run(repo.compare_and_swap(record, expected_revision=0))
    print("committed")
except InvalidInputError:
    print("stale")
except BudgetExceededError:
    print("capacity")
"""


def child(
    path: Path, store_id: str, updated: TaskRecord, mode: str
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-c", _CHILD, str(path), store_id, mode],
        input=updated.model_dump_json(),
        capture_output=True,
        text=True,
        timeout=30,
    )


@pytest.mark.asyncio
async def test_two_independent_processes_cas_only_once(tmp_path: Path, initial: TaskRecord) -> None:
    path = tmp_path / "tasks.sqlite"
    repo = SQLiteTaskRepository(path, create=True)
    await repo.create(initial)
    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [
            pool.submit(child, path, repo.store_id, started(initial), "race") for _ in range(2)
        ]
        results = [f.result() for f in futures]
    assert [r.returncode for r in results] == [0, 0], [r.stderr for r in results]
    assert sorted(r.stdout.strip() for r in results) == ["committed", "stale"]
    assert await repo.load(initial.key) == started(initial)


@pytest.mark.asyncio
async def test_two_independent_processes_cannot_overfill_store(
    tmp_path: Path,
    initial: TaskRecord,
) -> None:
    # Children must reopen with the exact persisted limits, not discover new limits.
    path = tmp_path / "tasks.sqlite"
    repo = SQLiteTaskRepository(path, create=True)
    # Fill all but one slot using bounded valid metadata.
    for number in range(repo.limits.max_records - 1):
        await repo.create(repin(initial, task_id=f"task-{number}"))
    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [
            pool.submit(child, path, repo.store_id, repin(initial, task_id=f"race-{n}"), "create")
            for n in range(2)
        ]
        results = [f.result() for f in futures]
    assert [r.returncode for r in results] == [0, 0], [r.stderr for r in results]
    assert sorted(r.stdout.strip() for r in results) == ["capacity", "committed"]


@pytest.mark.parametrize("boundary,revision", [("before", 0), ("after", 1)])
@pytest.mark.asyncio
async def test_abrupt_process_exit_preserves_only_committed_metadata(
    tmp_path: Path,
    initial: TaskRecord,
    boundary: str,
    revision: int,
) -> None:
    path = tmp_path / "tasks.sqlite"
    repo = SQLiteTaskRepository(path, create=True)
    await repo.create(initial)
    result = child(path, repo.store_id, started(initial), boundary)
    assert result.returncode == 23, result.stderr
    reopened = SQLiteTaskRepository(path, expected_store_id=repo.store_id)
    saved = await reopened.load(initial.key)
    assert saved.revision == revision
    assert len(saved.events) == revision + 1


class FaultingRepository(SQLiteTaskRepository):
    fault: str | None = None

    def _commit(self, connection: sqlite3.Connection) -> None:
        if self.fault is None:
            return super()._commit(connection)
        if self.fault == "after":
            super()._commit(connection)
        raise sqlite3.OperationalError("storage-secret-canary")


@pytest.mark.parametrize("boundary,revision", [("before", 0), ("after", 1)])
@pytest.mark.asyncio
async def test_uncertain_commit_retires_handle_and_requires_explicit_reopen(
    tmp_path: Path,
    initial: TaskRecord,
    boundary: str,
    revision: int,
) -> None:
    path = tmp_path / "tasks.sqlite"
    repo = FaultingRepository(path, create=True)
    await repo.create(initial)
    repo.fault = boundary
    with pytest.raises(ProviderUnavailableError) as error:
        await repo.compare_and_swap(started(initial), expected_revision=0)
    assert "canary" not in str(error.value)
    with pytest.raises(ProviderUnavailableError):
        await repo.load(initial.key)
    reopened = SQLiteTaskRepository(path, expected_store_id=repo.store_id)
    assert (await reopened.load(initial.key)).revision == revision


@pytest.mark.parametrize("boundary,exists", [("before", False), ("after", True)])
@pytest.mark.asyncio
async def test_uncertain_create_is_inspected_without_replay(
    tmp_path: Path,
    initial: TaskRecord,
    boundary: str,
    exists: bool,
) -> None:
    path = tmp_path / "tasks.sqlite"
    repo = FaultingRepository(path, create=True)
    repo.fault = boundary
    with pytest.raises(ProviderUnavailableError):
        await repo.create(initial)
    reopened = SQLiteTaskRepository(path, expected_store_id=repo.store_id)
    assert (await reopened.load(initial.key) is not None) == exists
    if exists:
        with pytest.raises(InvalidInputError):
            await reopened.create(initial)


@pytest.mark.asyncio
async def test_invalid_initial_or_missing_update_never_inserts(
    tmp_path: Path,
    initial: TaskRecord,
) -> None:
    repo = SQLiteTaskRepository(tmp_path / "tasks.sqlite", create=True)
    with pytest.raises(InvalidInputError):
        await repo.create(started(initial))
    with pytest.raises(InvalidInputError):
        await repo.compare_and_swap(started(initial), expected_revision=0)
    assert await repo.load(initial.key) is None


@pytest.mark.parametrize("boundary", ["deadline", "cancel"])
@pytest.mark.asyncio
async def test_lifecycle_withholds_reply_after_commit_on_timeout_or_cancellation(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    boundary: str,
) -> None:
    limits = LifecycleLimits(operation_timeout_seconds=0.1)
    demo = build_demo(limits=limits)
    path = tmp_path / "tasks.sqlite"
    repo = SQLiteTaskRepository(path, limits=limits, create=True)
    lifecycle = TaskLifecycle(repo, demo.policy, demo.verifier)
    commit = repo._commit

    def late_commit(connection: sqlite3.Connection) -> None:
        commit(connection)
        if boundary == "deadline":
            sleep(0.15)  # Demonstrate the documented non-preemptible synchronous port.
        else:
            task = asyncio.current_task()
            assert task is not None
            task.cancel()

    with monkeypatch.context() as patch:
        patch.setattr(repo, "_commit", late_commit)
        error = OperationTimeoutError if boundary == "deadline" else asyncio.CancelledError
        with pytest.raises(error):
            await asyncio.create_task(lifecycle.submit(demo.manifest, demo.principal))
    reopened = SQLiteTaskRepository(path, limits=limits, expected_store_id=repo.store_id)
    saved = await TaskLifecycle(reopened, demo.policy, demo.verifier).read(
        demo.manifest.task.task_id,
        demo.principal,
    )
    assert saved.state == TaskState.QUEUED and saved.revision == 0


@pytest.mark.asyncio
async def test_busy_storage_is_bounded_and_not_retried(tmp_path: Path, initial: TaskRecord) -> None:
    path = tmp_path / "tasks.sqlite"
    repo = SQLiteTaskRepository(path, create=True, wait_ms=0)
    await repo.create(initial)
    locker = sqlite3.connect(path, isolation_level=None)
    try:
        locker.execute("BEGIN IMMEDIATE")
        with pytest.raises(ProviderUnavailableError):
            await repo.compare_and_swap(started(initial), expected_revision=0)
    finally:
        locker.close()
    with pytest.raises(ProviderUnavailableError):
        await repo.load(initial.key)
    reopened = SQLiteTaskRepository(path, expected_store_id=repo.store_id)
    assert await reopened.load(initial.key) == initial


@pytest.mark.parametrize("case", ["closed", "pid", "deleted", "replaced", "garbage"])
@pytest.mark.asyncio
async def test_lost_or_invalid_storage_never_becomes_empty_success(
    tmp_path: Path,
    initial: TaskRecord,
    case: str,
) -> None:
    path = tmp_path / "tasks.sqlite"
    repo = SQLiteTaskRepository(path, create=True)
    await repo.create(initial)
    if case == "closed":
        repo.close()
    elif case == "pid":
        repo._pid = os.getpid() + 1
    elif case == "deleted":
        path.unlink()
    elif case == "replaced":
        replacement = tmp_path / "replacement.sqlite"
        other = SQLiteTaskRepository(replacement, create=True)
        other.close()
        os.replace(replacement, path)
    else:
        path.write_bytes(b"storage-secret-canary-not-sqlite")
    with pytest.raises((ProviderUnavailableError, VerificationFailedError)) as error:
        await repo.load(initial.key)
    assert "canary" not in str(error.value)
    if case == "deleted":
        assert not path.exists()


@pytest.mark.parametrize(
    "candidate,state", [("good", "SUCCEEDED"), ("wrong", "FAILED"), ("missing", "PARTIAL")]
)
@pytest.mark.asyncio
async def test_reopened_lifecycle_preserves_verifier_gating(
    tmp_path: Path, candidate: str, state: str
) -> None:
    demo = build_demo()
    path = tmp_path / "tasks.sqlite"
    repo = SQLiteTaskRepository(path, create=True)
    lifecycle = TaskLifecycle(repo, demo.policy, demo.verifier)
    record = await lifecycle.submit(demo.manifest, demo.principal)
    for kind in ("STARTED", "VERIFYING"):
        record = await lifecycle.advance(
            record.key.task_id,
            LifecycleCommand.model_validate(
                {
                    "kind": kind,
                    "expected_revision": record.revision,
                }
            ),
            demo.principal,
        )
    reopened = SQLiteTaskRepository(path, expected_store_id=repo.store_id)
    lifecycle = TaskLifecycle(reopened, demo.policy, demo.verifier)
    data = demo.reference.expected.model_dump(mode="json")
    if candidate == "wrong":
        data["summary"]["groups"][0]["amount_minor"] += 1
    elif candidate == "missing":
        data["summary"].update(status="unavailable", groups=[], missing_fields=["amount_minor"])
    record = await lifecycle.complete(record.key.task_id, record.revision, data, demo.principal)
    again = SQLiteTaskRepository(path, expected_store_id=repo.store_id)
    reader = TaskLifecycle(again, demo.policy, demo.verifier)
    assert await reader.read(record.key.task_id, demo.principal) == record
    assert record.state == state
    assert (record.result is not None) == (state == "SUCCEEDED")
    with pytest.raises(InvalidInputError):
        await reader.advance(
            record.key.task_id,
            LifecycleCommand(kind="STARTED", expected_revision=3),
            demo.principal,
        )
    demo.source.revoke()
    with pytest.raises(ForbiddenError):
        await reader.read(record.key.task_id, demo.principal)
    assert await again.load(record.key) == record  # Historical fact retained, release denied.


@pytest.mark.parametrize("change", ["tenant_id", "user_id", "scopes", "policy"])
@pytest.mark.asyncio
async def test_reopen_never_recreates_task_authority(tmp_path: Path, change: str) -> None:
    demo = build_demo()
    path = tmp_path / "tasks.sqlite"
    repo = SQLiteTaskRepository(path, create=True)
    lifecycle = TaskLifecycle(repo, demo.policy, demo.verifier)
    record = await lifecycle.submit(demo.manifest, demo.principal)
    reopened = SQLiteTaskRepository(path, expected_store_id=repo.store_id)
    reader = TaskLifecycle(reopened, demo.policy, demo.verifier)
    principal = demo.principal
    if change in {"tenant_id", "user_id"}:
        principal = principal.model_copy(update={change: "foreign"})
    elif change == "scopes":
        principal = principal.model_copy(update={"scopes": ()})
    else:
        demo.policy.revoke()
    with pytest.raises(ForbiddenError):
        await reader.read(record.key.task_id, principal)
    assert await reopened.load(record.key) == record


@pytest.mark.asyncio
async def test_durable_smoke_keeps_real_gates_pending() -> None:
    result = await run_smoke()
    assert result["state"] == "SUCCEEDED" and result["revision"] == 3
    assert result["reopened_verified_result"] is True
    assert result["provider_calls"] == result["tool_calls"] == result["runtime_executions"] == 0
    assert (
        result["worker_lease_checkpoint_resume"]
        == result["production_postgresql_auth"]
        == result["full_G5"]
        == "PENDING"
    )
