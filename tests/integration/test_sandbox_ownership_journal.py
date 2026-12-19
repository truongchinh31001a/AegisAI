"""Real local SQLite metadata transactions only; no runtime or external database."""

import sqlite3
from hashlib import sha256
from pathlib import Path
from uuid import uuid4

import pytest

from aegis.core.errors import (
    BudgetExceededError,
    ForbiddenError,
    InvalidInputError,
    ProviderUnavailableError,
    VerificationFailedError,
)
from aegis.core.sandbox_bridge import JournalSession, OwnershipRecord, OwnershipStoreConfig
from apps.adapters.sandbox_ownership_sqlite import SQLiteOwnershipJournal
from apps.sandbox_bridge_design import run_smoke


def record(session: JournalSession, execution_id: str = "exec") -> OwnershipRecord:
    return OwnershipRecord(
        store_id=session.store_id,
        lease_id=uuid4().hex,
        runtime_instance_id=uuid4().hex,
        token_digest=sha256(b"public-test-placeholder").hexdigest(),
        service_id="worker",
        tenant_id="A",
        user_id="user",
        task_id="task",
        execution_id=execution_id,
        snapshot_id="S1",
        plan_checksum="a" * 64,
        profile_checksum="b" * 64,
        request_checksum="c" * 64,
        state="CREATE_PENDING",
        revision=1,
        writer_fence=session.fence,
    )


def test_reopen_preserves_intent_and_events_then_fences_old_writer(tmp_path: Path) -> None:
    path = tmp_path / "ownership.sqlite3"
    first = SQLiteOwnershipJournal(path, create=True)
    session = first.claim()
    r = first.reserve(session, record(session), "worker")
    second = SQLiteOwnershipJournal(path, expected_store_id=first.store_id)
    try:
        assert second.load(session, "A", "worker", r.lease_id) == r
        assert len(second.events(session, "A", "worker")) == 1
        takeover = second.claim()
        loaded = second.load(takeover, "A", "worker", r.lease_id)
        assert loaded.state == "QUARANTINED" and loaded.writer_fence == takeover.fence
        with pytest.raises(ForbiddenError):
            first.load(session, "A", "worker", r.lease_id)
    finally:
        second.close()
        first.close()


def test_stale_cas_cannot_overwrite_newer_transition(tmp_path: Path) -> None:
    journal = SQLiteOwnershipJournal(tmp_path / "cas.sqlite3", create=True)
    try:
        session = journal.claim()
        r = journal.reserve(session, record(session), "worker")
        sealed = r.model_copy(update={"state": "SEALED", "commands_sealed": True, "revision": 2})
        journal.replace(session, 1, sealed, "worker")
        with pytest.raises(VerificationFailedError):
            journal.replace(
                session,
                1,
                r.model_copy(
                    update={"state": "QUARANTINED", "commands_sealed": True, "revision": 2}
                ),
                "worker",
            )
        assert journal.load(session, "A", "worker", r.lease_id) == sealed
        assert len(journal.events(session, "A", "worker")) == 2
    finally:
        journal.close()


@pytest.mark.parametrize("operation", ["reserve", "replace", "claim"])
def test_event_write_failure_rolls_back_record_and_session_atomically(
    tmp_path: Path, operation: str
) -> None:
    journal = SQLiteOwnershipJournal(tmp_path / "rollback.sqlite3", create=True)
    try:
        session = journal.claim()
        r = record(session)
        if operation != "reserve":
            journal.reserve(session, r, "worker")
        journal._connection.execute(
            "CREATE TRIGGER deny_event BEFORE INSERT ON events "
            "BEGIN SELECT RAISE(FAIL,'private-canary'); END"
        )
        with pytest.raises(VerificationFailedError) as exc:
            if operation == "reserve":
                journal.reserve(session, r, "worker")
            elif operation == "replace":
                journal.replace(
                    session,
                    1,
                    r.model_copy(
                        update={"state": "SEALED", "commands_sealed": True, "revision": 2}
                    ),
                    "worker",
                )
            else:
                journal.claim()
        assert "private-canary" not in str(exc.value)
        if operation == "reserve":
            with pytest.raises(ForbiddenError):
                journal.load(session, "A", "worker", r.lease_id)
        else:
            assert journal.load(session, "A", "worker", r.lease_id) == r
        assert len(journal.events(session, "A", "worker")) == (operation != "reserve")
    finally:
        journal.close()


@pytest.mark.parametrize("kind", ["records", "events", "takeover"])
def test_exhaustion_has_no_eviction_or_partial_mutation(tmp_path: Path, kind: str) -> None:
    config = OwnershipStoreConfig(
        max_records=1 if kind == "records" else 32, max_events=1 if kind != "records" else 512
    )
    journal = SQLiteOwnershipJournal(tmp_path / "caps.sqlite3", create=True, config=config)
    try:
        session = journal.claim()
        r = journal.reserve(session, record(session), "worker")
        with pytest.raises(BudgetExceededError):
            if kind == "records":
                journal.reserve(session, record(session, "other"), "worker")
            elif kind == "events":
                journal.replace(
                    session,
                    1,
                    r.model_copy(
                        update={"state": "SEALED", "commands_sealed": True, "revision": 2}
                    ),
                    "worker",
                )
            else:
                journal.claim()
        assert journal.load(session, "A", "worker", r.lease_id) == r
        assert len(journal.events(session, "A", "worker")) == 1
    finally:
        journal.close()


@pytest.mark.parametrize(
    "kind", ["missing", "empty", "corrupt", "foreign-store", "foreign-mode", "missing-pin"]
)
def test_reopen_never_silently_creates_or_repairs_missing_or_foreign_authority(
    tmp_path: Path, kind: str
) -> None:
    path = tmp_path / "reopen.sqlite3"
    store_id = "a" * 32
    if kind in {"foreign-store", "foreign-mode", "missing-pin"}:
        j = SQLiteOwnershipJournal(path, create=True)
        store_id = j.store_id
        j.close()
    elif kind == "empty":
        path.touch()
    elif kind == "corrupt":
        path.write_bytes(b"not a database")
    if kind == "foreign-mode":
        with sqlite3.connect(path) as connection:
            assert connection.execute("PRAGMA journal_mode=WAL").fetchone()[0] == "wal"
    expected = "f" * 32 if kind == "foreign-store" else None if kind == "missing-pin" else store_id
    with pytest.raises((ProviderUnavailableError, VerificationFailedError, InvalidInputError)):
        SQLiteOwnershipJournal(path, expected_store_id=expected)
    if kind == "missing":
        assert not path.exists()
    if kind == "foreign-mode":
        with sqlite3.connect(path) as connection:
            assert connection.execute("PRAGMA journal_mode").fetchone()[0] == "wal"


def test_exclusive_create_never_overwrites_existing_file(tmp_path: Path) -> None:
    path = tmp_path / "exists"
    path.write_bytes(b"preserve")
    with pytest.raises(ProviderUnavailableError):
        SQLiteOwnershipJournal(path, create=True)
    assert path.read_bytes() == b"preserve"


@pytest.mark.parametrize(
    "field", ["tenant_id", "service_id", "token_digest", "plan_checksum", "store_id"]
)
def test_record_authority_is_immutable_and_scoped(tmp_path: Path, field: str) -> None:
    journal = SQLiteOwnershipJournal(tmp_path / "scope.sqlite3", create=True)
    try:
        session = journal.claim()
        r = journal.reserve(session, record(session), "worker")
        value = (
            "f" * 64
            if field.endswith("digest") or field.endswith("checksum")
            else "f" * 32
            if field == "store_id"
            else "foreign"
        )
        changed = r.model_copy(
            update={"state": "SEALED", "commands_sealed": True, "revision": 2, field: value}
        )
        with pytest.raises((ForbiddenError, VerificationFailedError)):
            journal.replace(session, 1, changed, "worker")
        assert journal.load(session, "A", "worker", r.lease_id) == r
        assert journal.events(session, "B", "worker") == ()
    finally:
        journal.close()


def test_corruption_is_not_reported_as_absent_or_clean(tmp_path: Path) -> None:
    journal = SQLiteOwnershipJournal(tmp_path / "corrupt.sqlite3", create=True)
    try:
        session = journal.claim()
        r = journal.reserve(session, record(session), "worker")
        journal._connection.execute(
            "UPDATE ownership SET body=? WHERE lease_id=?", ('{"private-canary":true}', r.lease_id)
        )
        with pytest.raises(VerificationFailedError) as exc:
            journal.load(session, "A", "worker", r.lease_id)
        assert "private-canary" not in str(exc.value)
    finally:
        journal.close()


def test_offline_composition_reports_no_runtime_or_production_auth_acceptance() -> None:
    report = run_smoke()
    assert report["before_reopen"] == "CREATE_PENDING" and report["after_reopen"] == "QUARANTINED"
    assert report["after_mock_proof"] == "CLEANED" and report["writer_fence_advanced"] is True
    assert report["execution"] == "disabled" and report["production_auth"] == "NOT_IMPLEMENTED"
    assert report["daemon_connected"] is report["code_executed"] is False
    assert report["isolation"] == "NOT_RUN"


@pytest.mark.parametrize(
    "state", ["CREATE_PENDING", "CREATED", "START_PENDING", "RUNNING", "SEALED", "QUARANTINED"]
)
def test_takeover_quarantines_every_nonterminal_crash_window(tmp_path: Path, state: str) -> None:
    path = tmp_path / "crash.sqlite3"
    j = SQLiteOwnershipJournal(path, create=True)
    session = j.claim()
    r = j.reserve(session, record(session), "worker")
    sequence = ["CREATED", "START_PENDING", "RUNNING", "SEALED", "QUARANTINED"]
    try:
        if state != "CREATE_PENDING":
            for step in sequence:
                updated = r.model_copy(
                    update={
                        "state": step,
                        "revision": r.revision + 1,
                        "resource_id": r.resource_id or "f" * 32,
                        "commands_sealed": step in {"SEALED", "QUARANTINED"},
                    }
                )
                r = j.replace(session, r.revision, updated, "worker")
                if step == state:
                    break
        store_id = j.store_id
    finally:
        j.close()
    reopened = SQLiteOwnershipJournal(path, expected_store_id=store_id)
    try:
        recovered = reopened.claim()
        found = reopened.load(recovered, "A", "worker", r.lease_id)
        assert found.state == "QUARANTINED" and not found.cleanup_verified
        assert found.resource_id == r.resource_id and found.revision == r.revision + 1
    finally:
        reopened.close()


def test_closed_connection_has_a_safe_storage_error(tmp_path: Path) -> None:
    journal = SQLiteOwnershipJournal(tmp_path / "closed.sqlite3", create=True)
    session = journal.claim()
    journal.close()
    with pytest.raises(ProviderUnavailableError):
        journal.load(session, "A", "worker", "a" * 32)


def test_reopen_cannot_silently_expand_persisted_limits(tmp_path: Path) -> None:
    path = tmp_path / "limits.sqlite3"
    j = SQLiteOwnershipJournal(path, create=True, config=OwnershipStoreConfig(max_records=1))
    store_id = j.store_id
    j.close()
    with pytest.raises(InvalidInputError):
        SQLiteOwnershipJournal(
            path, expected_store_id=store_id, config=OwnershipStoreConfig(max_records=2)
        )
