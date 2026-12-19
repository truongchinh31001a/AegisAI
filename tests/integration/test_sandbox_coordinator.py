"""P4-11 local interprocess coordination tests; no daemon or submitted code."""

import asyncio
import multiprocessing
import os
import sqlite3
from collections.abc import Iterator
from datetime import UTC, datetime
from multiprocessing.connection import Connection
from pathlib import Path
from uuid import uuid4

import pytest
from test_sandbox_independent_backend import Pair
from test_sandbox_independent_backend import pair as pair

from aegis.core.errors import (
    ForbiddenError,
    InvalidInputError,
    ProviderUnavailableError,
    VerificationFailedError,
)
from aegis.core.sandbox_effects import FakeEffectConsumerConfig
from aegis.sandbox.bridge_policy import BridgePolicyConfig, InMemoryBridgePolicy
from apps.adapters.sandbox_backend_sqlite import SQLiteIndependentFakeBackend
from apps.adapters.sandbox_bridge_mock import MockBridgeAuthenticator, MockOwnershipObserver
from apps.adapters.sandbox_coordinator_sqlite import SQLiteBootstrapCoordinator
from apps.adapters.sandbox_independent_journal import SQLiteIndependentEffectJournal
from apps.sandbox_independent_effects import IndependentComposition, compose_independent_effects


@pytest.fixture
def coordinator(pair: Pair, tmp_path: Path) -> Iterator[SQLiteBootstrapCoordinator]:
    value = SQLiteBootstrapCoordinator(
        tmp_path / "coordinator.sqlite3",
        backend_id=pair.backend_id,
        journal_store_id=pair.journal_id,
        create=True,
        wait_ms=0,
    )
    try:
        yield value
    finally:
        value.close()


def compose(p: Pair, c: SQLiteBootstrapCoordinator) -> IndependentComposition:
    return compose_independent_effects(
        journal=p.journal,
        backend=p.backend,
        authenticator=p.auth,
        policy=p.policy,
        observer=p.observer,
        clock=lambda: p.now[0],
        config=FakeEffectConsumerConfig(consumer_id="coordinated"),
        coordinator=c,
    )


def reopen(c: SQLiteBootstrapCoordinator, p: Pair) -> SQLiteBootstrapCoordinator:
    return SQLiteBootstrapCoordinator(
        c._path,
        backend_id=p.backend_id,
        journal_store_id=p.journal_id,
        expected_coordinator_id=c.coordinator_id,
        wait_ms=0,
    )


def counters(p: Pair) -> tuple[int, str, int]:
    epoch, phase = p.backend._connection.execute("SELECT epoch,phase FROM backend_meta").fetchone()
    fence = p.journal._connection.execute("SELECT fence FROM journal_meta").fetchone()[0]
    return epoch, phase, fence


def test_coordinated_takeover_fences_old_work_and_keeps_backend_independent(
    pair: Pair, coordinator: SQLiteBootstrapCoordinator
) -> None:
    p = pair
    p.register(p.prepare(p.intent()))
    before = counters(p)
    result = compose(p, coordinator)
    assert counters(p) == (before[0] + 1, "ACTIVE", before[2] + 1)
    with pytest.raises(ForbiddenError):
        p.lookup()
    p.journal.close()
    assert p.backend.lookup(p.credential, result.fence, p.lease, "CREATE").state == "ABORTED"
    assert p.count() == 0
    tables = coordinator._connection.execute("SELECT name FROM sqlite_master").fetchall()
    assert [r[0] for r in tables] == ["coordinator_meta"]
    assert len(coordinator._connection.execute("PRAGMA database_list").fetchall()) == 1


@pytest.mark.parametrize("pin", ["backend", "journal", "coordinator"])
def test_reopen_requires_all_retained_pins(
    pair: Pair, coordinator: SQLiteBootstrapCoordinator, pin: str
) -> None:
    kwargs = {
        "backend_id": pair.backend_id,
        "journal_store_id": pair.journal_id,
        "expected_coordinator_id": coordinator.coordinator_id,
    }
    kwargs[
        {
            "backend": "backend_id",
            "journal": "journal_store_id",
            "coordinator": "expected_coordinator_id",
        }[pin]
    ] = uuid4().hex
    before = counters(pair)
    with pytest.raises(VerificationFailedError):
        SQLiteBootstrapCoordinator(coordinator._path, **kwargs)
    assert counters(pair) == before


@pytest.mark.parametrize("wait_ms", [-1, 1001, True, 0.1, float("nan")])
def test_invalid_wait_budget_is_rejected_before_file_creation(
    pair: Pair, tmp_path: Path, wait_ms: object
) -> None:
    path = tmp_path / "invalid.sqlite3"
    with pytest.raises(InvalidInputError):
        SQLiteBootstrapCoordinator(
            path,
            backend_id=pair.backend_id,
            journal_store_id=pair.journal_id,
            create=True,
            wait_ms=wait_ms,  # type: ignore[arg-type]
        )
    assert not path.exists()


@pytest.mark.parametrize("mode", ["missing", "unpinned", "duplicate", "pin-on-create"])
def test_creation_and_reopen_are_explicit(
    pair: Pair, coordinator: SQLiteBootstrapCoordinator, tmp_path: Path, mode: str
) -> None:
    p, c = pair, coordinator
    with pytest.raises((InvalidInputError, ProviderUnavailableError)):
        SQLiteBootstrapCoordinator(
            tmp_path / "missing.sqlite3" if mode == "missing" else c._path,
            backend_id=p.backend_id,
            journal_store_id=p.journal_id,
            create=mode in {"duplicate", "pin-on-create"},
            expected_coordinator_id=None if mode in {"unpinned", "duplicate"} else c.coordinator_id,
        )
    with c.hold():
        c.check()


@pytest.mark.parametrize("field", ["backend_id", "journal_store_id", "expected_coordinator_id"])
def test_invalid_pin_rejected_before_any_file_creation(
    pair: Pair, tmp_path: Path, field: str
) -> None:
    path = tmp_path / "invalid-pin.sqlite3"
    kwargs = {"backend_id": pair.backend_id, "journal_store_id": pair.journal_id}
    kwargs[field] = "invalid"
    with pytest.raises(InvalidInputError):
        SQLiteBootstrapCoordinator(path, create=field != "expected_coordinator_id", **kwargs)
    assert not path.exists()


def test_missing_required_pin_rejected_before_creation(pair: Pair, tmp_path: Path) -> None:
    path = tmp_path / "missing-pin.sqlite3"
    with pytest.raises(InvalidInputError):
        SQLiteBootstrapCoordinator(
            path,
            backend_id=None,
            journal_store_id=pair.journal_id,
            create=True,  # type: ignore[arg-type]
        )
    assert not path.exists()


@pytest.mark.parametrize("mutation", ["delete", "version", "backend", "extra-table", "sync"])
def test_corrupt_coordinator_blocks_bootstrap_without_touching_authorities(
    pair: Pair, coordinator: SQLiteBootstrapCoordinator, mutation: str
) -> None:
    c = coordinator
    before = counters(pair)
    sql = {
        "delete": "DELETE FROM coordinator_meta",
        "version": "UPDATE coordinator_meta SET version='wrong'",
        "backend": "UPDATE coordinator_meta SET backend_id='wrong'",
        "extra-table": "CREATE TABLE unexpected (id INTEGER)",
        "sync": "PRAGMA synchronous=OFF",
    }[mutation]
    c._connection.execute(sql)
    with pytest.raises(VerificationFailedError):
        compose(pair, c)
    assert counters(pair) == before and not c._connection.in_transaction


def test_wrong_pair_pin_and_invalid_config_cannot_quiesce(
    pair: Pair, coordinator: SQLiteBootstrapCoordinator, tmp_path: Path
) -> None:
    p = pair
    before = counters(p)
    wrong = SQLiteBootstrapCoordinator(
        tmp_path / "wrong.sqlite3",
        backend_id=uuid4().hex,
        journal_store_id=p.journal_id,
        create=True,
    )
    try:
        with pytest.raises(VerificationFailedError):
            compose(p, wrong)
    finally:
        wrong.close()
    with pytest.raises(InvalidInputError):
        compose_independent_effects(
            journal=p.journal,
            backend=p.backend,
            authenticator=p.auth,
            policy=p.policy,
            observer=p.observer,
            clock=lambda: p.now[0],
            coordinator=coordinator,
            config=FakeEffectConsumerConfig.model_construct(consumer_id=""),
        )
    assert counters(p) == before


@pytest.mark.parametrize("stage", ["quiesce", "claim", "activate"])
@pytest.mark.parametrize("cancel", [False, True])
def test_bootstrap_error_or_cancellation_releases_mutex_without_rollback_inference(
    pair: Pair,
    coordinator: SQLiteBootstrapCoordinator,
    monkeypatch: pytest.MonkeyPatch,
    stage: str,
    cancel: bool,
) -> None:
    p, c = pair, coordinator
    target = p.journal if stage == "claim" else p.backend
    before = counters(p)

    def fail(*args: object) -> None:
        raise asyncio.CancelledError() if cancel else ProviderUnavailableError()

    with monkeypatch.context() as patch:
        patch.setattr(target, stage, fail)
        with pytest.raises(asyncio.CancelledError if cancel else ProviderUnavailableError):
            compose(p, c)
    expected = {
        "quiesce": before,
        "claim": (before[0] + 1, "SEALED", before[2]),
        "activate": (before[0] + 1, "SEALED", before[2] + 1),
    }
    assert counters(p) == expected[stage]
    other = reopen(c, p)
    try:
        assert compose(p, other).fence.phase == "ACTIVE"
    finally:
        other.close()


@pytest.mark.parametrize("stage", ["quiesce", "claim", "activate"])
def test_lost_lock_at_each_boundary_prevents_later_steps_and_publication(
    pair: Pair,
    coordinator: SQLiteBootstrapCoordinator,
    monkeypatch: pytest.MonkeyPatch,
    stage: str,
) -> None:
    p, c = pair, coordinator
    target = p.journal if stage == "claim" else p.backend
    original = getattr(target, stage)
    before = counters(p)

    def lose(*args: object) -> object:
        result = original(*args)
        c._connection.execute("ROLLBACK")
        return result

    with monkeypatch.context() as patch:
        patch.setattr(target, stage, lose)
        with pytest.raises(VerificationFailedError):
            compose(p, c)
    assert counters(p) == (
        before[0] + 1,
        "ACTIVE" if stage == "activate" else "SEALED",
        before[2] + int(stage != "quiesce"),
    )
    with pytest.raises(ProviderUnavailableError):
        compose(p, c)
    other = reopen(c, p)
    try:
        assert compose(p, other).fence.phase == "ACTIVE"
    finally:
        other.close()


class ReleaseFault:
    def __init__(self, connection: sqlite3.Connection, after: bool) -> None:
        self.real, self.after = connection, after

    @property
    def in_transaction(self) -> bool:
        return self.real.in_transaction

    def execute(self, sql: str, parameters: tuple[object, ...] = ()) -> sqlite3.Cursor:
        if sql == "ROLLBACK":
            if self.after:
                self.real.execute(sql)
            raise sqlite3.OperationalError("private coordinator release failure")
        return self.real.execute(sql, parameters)

    def close(self) -> None:
        self.real.close()


@pytest.mark.parametrize("after", [False, True])
def test_uncertain_release_suppresses_composition_and_requires_explicit_reopen(
    pair: Pair, coordinator: SQLiteBootstrapCoordinator, after: bool
) -> None:
    p, c = pair, coordinator
    before = counters(p)
    c._connection = ReleaseFault(c._connection, after)  # type: ignore[assignment]
    with pytest.raises(ProviderUnavailableError) as error:
        compose(p, c)
    assert "private" not in str(error.value)
    assert counters(p) == (before[0] + 1, "ACTIVE", before[2] + 1)
    with pytest.raises(ProviderUnavailableError):
        compose(p, c)
    other = reopen(c, p)
    try:
        assert compose(p, other).fence.epoch == before[0] + 2
    finally:
        other.close()


def test_no_reentrant_hold_or_close_and_no_inherited_process_handle(
    coordinator: SQLiteBootstrapCoordinator,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    c = coordinator
    with c.hold():
        with pytest.raises(InvalidInputError), c.hold():
            pass
        with pytest.raises(InvalidInputError):
            c.close()
        c.check()
    with monkeypatch.context() as patch:
        patch.setattr(c, "_pid", os.getpid() + 1)
        with pytest.raises(ProviderUnavailableError), c.hold():
            pass
    with c.hold():
        c.check()


class AcquireFault(ReleaseFault):
    def execute(self, sql: str, parameters: tuple[object, ...] = ()) -> sqlite3.Cursor:
        if sql == "BEGIN IMMEDIATE":
            if self.after:
                self.real.execute(sql)
            raise sqlite3.OperationalError("private coordinator acquire failure")
        return self.real.execute(sql, parameters)


@pytest.mark.parametrize("after", [False, True])
def test_failed_acquisition_cannot_leak_lock_or_mutate_backend(
    pair: Pair, coordinator: SQLiteBootstrapCoordinator, after: bool
) -> None:
    p, c = pair, coordinator
    before = counters(p)
    c._connection = AcquireFault(c._connection, after)  # type: ignore[assignment]
    with pytest.raises(ProviderUnavailableError) as error:
        compose(p, c)
    assert "private" not in str(error.value)
    assert counters(p) == before
    other = reopen(c, p)
    try:
        assert compose(p, other).fence.epoch == before[0] + 1
    finally:
        other.close()


def test_cancellation_is_preserved_even_when_mutex_release_fails(
    pair: Pair, coordinator: SQLiteBootstrapCoordinator
) -> None:
    c = coordinator
    c._connection = ReleaseFault(c._connection, False)  # type: ignore[assignment]
    with pytest.raises(asyncio.CancelledError), c.hold():
        raise asyncio.CancelledError()
    with pytest.raises(ProviderUnavailableError), c.hold():
        pass
    other = reopen(c, pair)
    try:
        with other.hold():
            other.check()
    finally:
        other.close()


def test_coordinator_does_not_grant_run_authority_or_become_lookup_dependency(
    pair: Pair, coordinator: SQLiteBootstrapCoordinator
) -> None:
    p = pair
    value = compose(p, coordinator)
    p.bridge, p.fence = value.bridge, value.fence
    intent = p.intent()
    p.auth.replace(())
    with pytest.raises(ForbiddenError):
        asyncio.run(value.consumer.consume(p.credential, intent))
    assert p.count() == 0
    coordinator.close()
    p.journal.close()
    p.restore_auth()
    assert p.lookup().state == "UNKNOWN"


def _hold_in_child(
    pipe: Connection,
    path: Path,
    backend_id: str,
    journal_id: str,
    coordinator_id: str,
    abrupt: bool,
) -> None:
    c = SQLiteBootstrapCoordinator(
        path,
        backend_id=backend_id,
        journal_store_id=journal_id,
        expected_coordinator_id=coordinator_id,
        wait_ms=0,
    )
    try:
        with c.hold():
            pipe.send("held")
            if not pipe.poll(10) or pipe.recv() != "release":
                raise AssertionError("Parent did not release metadata helper")
            if abrupt:
                os._exit(0)  # Trusted metadata helper only; exercise OS SQLite-lock release.
    finally:
        c.close()
        pipe.close()


@pytest.mark.parametrize("abrupt", [False, True])
def test_spawned_process_lock_blocks_parent_and_exit_allows_new_bootstrap(
    pair: Pair,
    coordinator: SQLiteBootstrapCoordinator,
    abrupt: bool,
) -> None:
    p, c = pair, coordinator
    ctx = multiprocessing.get_context("spawn")
    parent, child = ctx.Pipe()
    worker = ctx.Process(
        target=_hold_in_child,
        args=(child, c._path, p.backend_id, p.journal_id, c.coordinator_id, abrupt),
    )
    before = counters(p)
    worker.start()
    child.close()
    try:
        assert parent.poll(10) and parent.recv() == "held"
        with pytest.raises(ProviderUnavailableError):
            compose(p, c)
        assert counters(p) == before
        parent.send("release")
        worker.join(timeout=10)
        assert not worker.is_alive() and worker.exitcode == 0
        assert compose(p, c).fence.epoch == before[0] + 1
    finally:
        if worker.is_alive():
            worker.terminate()
            worker.join(timeout=5)
        parent.close()
        worker.close()


def _bootstrap_in_child(
    pipe: Connection,
    path: Path,
    journal_path: Path,
    backend_path: Path,
    backend_id: str,
    journal_id: str,
    coordinator_id: str,
) -> None:
    auth = MockBridgeAuthenticator(())
    policy = InMemoryBridgePolicy(BridgePolicyConfig(policy_version="v1"))
    c = SQLiteBootstrapCoordinator(
        path,
        backend_id=backend_id,
        journal_store_id=journal_id,
        expected_coordinator_id=coordinator_id,
        wait_ms=0,
    )
    journal = SQLiteIndependentEffectJournal(
        journal_path,
        backend_id=backend_id,
        expected_store_id=journal_id,
    )
    backend = SQLiteIndependentFakeBackend(
        backend_path,
        backend_id=backend_id,
        journal_store_id=journal_id,
        authenticator=auth,
        policy=policy,
        clock=lambda: datetime.now(UTC),
    )
    original = backend.quiesce

    def pause() -> object:
        sealed = original()
        pipe.send("quiesced")
        if not pipe.poll(10) or pipe.recv() != "resume":
            raise AssertionError("Parent did not resume metadata bootstrap")
        return sealed

    backend.quiesce = pause  # type: ignore[assignment]
    try:
        value = compose_independent_effects(
            journal=journal,
            backend=backend,
            authenticator=auth,
            policy=policy,
            observer=MockOwnershipObserver(),
            clock=lambda: datetime.now(UTC),
            config=FakeEffectConsumerConfig(consumer_id="child"),
            coordinator=c,
        )
        pipe.send((value.fence.epoch, value.bridge.session.fence))
    finally:
        backend.close()
        journal.close()
        c.close()
        pipe.close()


def test_two_process_bootstraps_cannot_interleave_quiesce_claim_activate(
    pair: Pair,
    coordinator: SQLiteBootstrapCoordinator,
) -> None:
    p, c = pair, coordinator
    p.register(p.prepare(p.intent()))
    before = counters(p)
    ctx = multiprocessing.get_context("spawn")
    parent, child = ctx.Pipe()
    worker = ctx.Process(
        target=_bootstrap_in_child,
        args=(
            child,
            c._path,
            p.journal_path,
            p.backend_path,
            p.backend_id,
            p.journal_id,
            c.coordinator_id,
        ),
    )
    worker.start()
    child.close()
    try:
        assert parent.poll(10) and parent.recv() == "quiesced"
        with pytest.raises(ProviderUnavailableError):
            compose(p, c)
        assert counters(p) == (before[0] + 1, "SEALED", before[2])
        parent.send("resume")
        assert parent.poll(10)
        old_epoch, old_journal_fence = parent.recv()
        worker.join(timeout=10)
        assert not worker.is_alive() and worker.exitcode == 0
        value = compose(p, c)
        assert (value.fence.epoch, value.bridge.session.fence) == (
            old_epoch + 1,
            old_journal_fence + 1,
        )
        p.journal.close()
        assert p.backend.lookup(p.credential, value.fence, p.lease, "CREATE").state == "ABORTED"
        assert p.count() == 0
    finally:
        if worker.is_alive():
            worker.terminate()
            worker.join(timeout=5)
        parent.close()
        worker.close()
