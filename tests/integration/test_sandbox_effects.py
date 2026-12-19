"""P4-07 synthetic effect/crash windows. Never run submitted code or contact a daemon."""

import asyncio
import sqlite3
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from secrets import token_urlsafe
from uuid import uuid4

import pytest
from pydantic import SecretStr

from aegis.core.errors import (
    ForbiddenError,
    InvalidInputError,
    OperationTimeoutError,
    ProviderUnavailableError,
    VerificationFailedError,
)
from aegis.core.sandbox_bridge import BridgeIdentity, BridgeIntent, JournalSession, OwnershipRecord
from aegis.core.sandbox_effects import (
    AuthorityCheck,
    EffectAdmission,
    EffectKind,
    FakeEffectConsumerConfig,
    FakeEffectReceipt,
)
from aegis.core.sandbox_launcher import SandboxLaunchPlan
from aegis.core.sandbox_runtime import RuntimeLease
from aegis.sandbox.bridge import AuthenticatedBridgeDesign
from aegis.sandbox.bridge_policy import BridgePolicyConfig, BridgeRunGrant, InMemoryBridgePolicy
from aegis.sandbox.effects import FakeEffectConsumer
from aegis.sandbox.planning import SandboxPlanner
from apps.adapters.sandbox_bridge_mock import (
    MockBridgeAuthenticator,
    MockBridgeCredential,
    MockOwnershipObserver,
)
from apps.adapters.sandbox_effects_sqlite import SQLiteFakeEffectBackend, SQLiteFakeEffectJournal
from apps.adapters.sandbox_ownership_sqlite import SQLiteOwnershipJournal
from apps.sandbox_runtime_smoke import mock_design
from apps.sandbox_smoke import demo_policy, demo_principal, demo_spec


@dataclass
class Rig:
    path: Path
    journal: SQLiteFakeEffectJournal
    bridge: AuthenticatedBridgeDesign
    auth: MockBridgeAuthenticator
    policy: InMemoryBridgePolicy
    observer: MockOwnershipObserver
    credential: SecretStr
    identity: BridgeIdentity
    plan: SandboxLaunchPlan
    lease: RuntimeLease
    now: list[datetime]

    def compose_bridge(self) -> AuthenticatedBridgeDesign:
        return AuthenticatedBridgeDesign(
            journal=self.journal,
            authenticator=self.auth,
            policy=self.policy,
            observer=self.observer,
            clock=lambda: self.now[0],
        )

    def consumer(
        self,
        backend: SQLiteFakeEffectBackend | None = None,
        *,
        name: str = "consumer",
        timeout: float = 1.0,
    ) -> FakeEffectConsumer:
        return FakeEffectConsumer(
            bridge=self.bridge,
            journal=self.journal,
            backend=SQLiteFakeEffectBackend(self.journal) if backend is None else backend,
            config=FakeEffectConsumerConfig(consumer_id=name, operation_timeout_seconds=timeout),
        )

    def intent(self) -> BridgeIntent:
        return self.bridge.prepare_create(self.credential, self.plan, self.lease)

    def proof_count(self) -> int:
        return int(
            self.journal._connection.execute(
                "SELECT count(*) FROM fake_effect_receipts"
            ).fetchone()[0]
        )

    def admission(self) -> EffectAdmission:
        return self.journal._decode_effect(
            self.journal._connection.execute(
                "SELECT * FROM effect_admissions WHERE effect='CREATE'"
            ).fetchone()
        )

    def restore_auth(self) -> None:
        self.auth.replace((MockBridgeCredential(secret=self.credential, identity=self.identity),))

    def reopen(self) -> None:
        pin = self.journal.store_id
        self.journal.close()
        self.journal = SQLiteFakeEffectJournal(self.path, expected_store_id=pin)
        self.bridge = self.compose_bridge()


@pytest.fixture
def rig(tmp_path: Path) -> Iterator[Rig]:
    now = [datetime(2026, 12, 1, tzinfo=UTC)]
    plan = SandboxPlanner(mock_design().profile, policy=demo_policy()).plan(
        demo_spec(), (), demo_principal()
    )
    identity = BridgeIdentity(
        service_id="worker",
        tenant_id="A",
        credential_id="test",
        policy_version="v1",
        scopes=("launcher:run", "launcher:cleanup"),
        not_before=now[0] - timedelta(seconds=1),
        expires_at=now[0] + timedelta(minutes=5),
    )
    credential = SecretStr(token_urlsafe(32))
    auth = MockBridgeAuthenticator((MockBridgeCredential(secret=credential, identity=identity),))
    policy = InMemoryBridgePolicy(
        BridgePolicyConfig(
            policy_version="v1",
            grants=(
                BridgeRunGrant(service_id="worker", tenant_id="A", plan_checksum=plan.checksum),
            ),
        )
    )
    observer = MockOwnershipObserver()
    path = tmp_path / "fake-effects.sqlite3"
    journal = SQLiteFakeEffectJournal(path, create=True)
    bridge = AuthenticatedBridgeDesign(
        journal=journal, authenticator=auth, policy=policy, observer=observer, clock=lambda: now[0]
    )
    lease = RuntimeLease(
        runtime_instance_id=uuid4().hex,
        lease_id=uuid4().hex,
        ownership_token=uuid4().hex,
        plan_checksum=plan.checksum,
    )
    r = Rig(path, journal, bridge, auth, policy, observer, credential, identity, plan, lease, now)
    try:
        yield r
    finally:
        r.journal.close()


class HookBackend(SQLiteFakeEffectBackend):
    def __init__(
        self,
        journal: SQLiteFakeEffectJournal,
        *,
        before: Callable[[], None] | None = None,
        after: Callable[[], None] | None = None,
    ) -> None:
        super().__init__(journal)
        self.before, self.after = before, after

    async def apply(
        self, admission: EffectAdmission, authorize: AuthorityCheck
    ) -> FakeEffectReceipt:
        if self.before:
            self.before()
        result = await super().apply(admission, authorize)
        if self.after:
            self.after()
        return result


class PausedBackend(SQLiteFakeEffectBackend):
    def __init__(self, journal: SQLiteFakeEffectJournal, *, after: bool) -> None:
        super().__init__(journal)
        self.after = after
        self.entered, self.release = asyncio.Event(), asyncio.Event()

    async def apply(
        self, admission: EffectAdmission, authorize: AuthorityCheck
    ) -> FakeEffectReceipt:
        result = await super().apply(admission, authorize) if self.after else None
        self.entered.set()
        await self.release.wait()
        return await super().apply(admission, authorize) if result is None else result


def admit(r: Rig, intent: BridgeIntent) -> EffectAdmission:
    return r.journal.admit_effect(
        r.bridge.session,
        intent,
        "crash-window",
        lambda: r.bridge.check_effect_authority(r.credential, intent),
    )


def begin(r: Rig, intent: BridgeIntent, admission: EffectAdmission) -> EffectAdmission:
    return r.journal.begin_effect(
        r.bridge.session, admission, lambda: r.bridge.check_effect_authority(r.credential, intent)
    )


@pytest.mark.asyncio
async def test_create_start_lifecycle_tracks_synthetic_outcomes_without_changing_bridge_state(
    rig: Rig,
) -> None:
    r = rig
    intent = r.intent()
    created = await r.consumer().consume(r.credential, intent)
    assert created.state == "APPLIED" and created.outcome is not None
    assert r.bridge.recovery_status(r.credential, r.lease.lease_id).state == "CREATE_PENDING"
    r.observer.state, r.observer.resource_id, r.observer.creation_settled = (
        "CREATED",
        created.outcome.resource_id,
        True,
    )
    known = r.bridge.confirm(r.credential, r.lease, revision=1)
    start = r.bridge.prepare_start(r.credential, r.lease, revision=known.revision)
    started = await r.consumer().consume(r.credential, start)
    assert (
        started.outcome is not None and started.outcome.resource_id == created.outcome.resource_id
    )
    assert r.proof_count() == 2
    assert r.bridge.recovery_status(r.credential, r.lease.lease_id).state == "START_PENDING"
    assert started.execution == "disabled" and started.mode == "synthetic-only"
    assert r.journal._connection.execute("SELECT count(*) FROM effect_events").fetchone()[0] == 6
    raw = r.path.read_bytes()
    assert r.credential.get_secret_value().encode() not in raw
    assert r.lease.ownership_token.encode() not in raw
    assert demo_spec().code.encode() not in raw


@pytest.mark.parametrize("window", ["ADMITTED", "DISPATCHING", "FAKE_APPLIED", "OUTCOME_COMMITTED"])
def test_local_crash_snapshots_reopen_without_effect_replay(rig: Rig, window: str) -> None:
    r = rig
    intent = r.intent()
    admission = admit(r, intent)
    if window != "ADMITTED":
        admission = begin(r, intent, admission)
    if window in {"FAKE_APPLIED", "OUTCOME_COMMITTED"}:
        receipt = r.journal.record_fake_effect(
            admission, lambda: r.bridge.check_effect_authority(r.credential, intent)
        )
        if window == "OUTCOME_COMMITTED":
            r.journal.complete_effect(r.bridge.session, admission, receipt)
    expected = 1 if window in {"FAKE_APPLIED", "OUTCOME_COMMITTED"} else 0
    # Simulated interruption boundary: close without invoking consumer finally.
    r.reopen()
    assert r.bridge.recovery_status(r.credential, r.lease.lease_id).state == "QUARANTINED"
    recovered = r.consumer().recover(r.credential, r.lease, "CREATE")
    assert recovered.state == ("APPLIED" if expected else "ABORTED")
    assert r.proof_count() == expected
    assert r.consumer().recover(r.credential, r.lease, "CREATE") == recovered
    with pytest.raises((ForbiddenError, VerificationFailedError)):
        r.journal.record_fake_effect(admission, lambda: None)
    assert r.proof_count() == expected


@pytest.mark.asyncio
async def test_competing_consumers_and_repeat_calls_cannot_duplicate_effect(rig: Rig) -> None:
    r = rig
    intent = r.intent()
    results = await asyncio.gather(
        r.consumer(name="one").consume(r.credential, intent),
        r.consumer(name="two").consume(r.credential, intent),
        return_exceptions=True,
    )
    assert sum(isinstance(v, EffectAdmission) for v in results) == 1
    assert sum(isinstance(v, VerificationFailedError) for v in results) == 1
    with pytest.raises(VerificationFailedError):
        await r.consumer(name="three").consume(r.credential, intent)
    assert r.proof_count() == 1
    assert r.admission().state == "APPLIED"


@pytest.mark.parametrize("point", ["admit", "before-effect", "after-effect", "outcome"])
@pytest.mark.asyncio
async def test_credential_revocation_cannot_be_replaced_by_saved_admission(
    rig: Rig, point: str
) -> None:
    r = rig
    intent = r.intent()

    def revoke() -> None:
        r.auth.replace(())

    backend = HookBackend(
        r.journal,
        before=revoke if point == "before-effect" else None,
        after=revoke if point == "after-effect" else None,
    )
    if point == "admit":
        original = r.journal.admit_effect

        def wrapped(
            session: JournalSession,
            intent: BridgeIntent,
            consumer_id: str,
            authorize: AuthorityCheck,
        ) -> EffectAdmission:
            result = original(session, intent, consumer_id, authorize)
            revoke()
            return result

        r.journal.admit_effect = wrapped  # type: ignore[method-assign]
    if point == "outcome":
        original_complete = r.journal.complete_effect

        def complete(
            session: JournalSession, admission: EffectAdmission, receipt: FakeEffectReceipt
        ) -> EffectAdmission:
            result = original_complete(session, admission, receipt)
            revoke()
            return result

        r.journal.complete_effect = complete  # type: ignore[method-assign]
    with pytest.raises(ForbiddenError):
        await r.consumer(backend).consume(r.credential, intent)
    assert r.proof_count() == (1 if point in {"after-effect", "outcome"} else 0)
    assert (
        r.admission().state
        == {
            "admit": "ABORTED",
            "before-effect": "UNKNOWN",
            "after-effect": "APPLIED",
            "outcome": "APPLIED",
        }[point]
    )
    r.restore_auth()
    with pytest.raises(VerificationFailedError):
        await r.consumer().consume(r.credential, intent)


@pytest.mark.parametrize("loss", ["policy", "expiry", "seal", "takeover", "closed-storage"])
@pytest.mark.asyncio
async def test_backend_enforces_current_authority_and_epoch_after_await(
    rig: Rig, loss: str
) -> None:
    r = rig
    intent = r.intent()

    def revoke() -> None:
        if loss == "policy":
            r.policy.replace(BridgePolicyConfig(policy_version="v1"))
        elif loss == "expiry":
            r.now[0] = r.identity.expires_at
        elif loss == "seal":
            r.bridge.reconcile(r.credential, r.lease)
        elif loss == "takeover":
            r.journal.claim()
        else:
            r.journal.close()

    with pytest.raises((ForbiddenError, VerificationFailedError, ProviderUnavailableError)):
        await r.consumer(HookBackend(r.journal, before=revoke)).consume(r.credential, intent)
    if loss == "closed-storage":
        r.reopen()
    assert r.proof_count() == 0
    if loss == "takeover":
        r.bridge = r.compose_bridge()
        assert r.consumer().recover(r.credential, r.lease, "CREATE").state == "ABORTED"


@pytest.mark.parametrize("after", [False, True])
@pytest.mark.asyncio
async def test_cancel_retains_unknown_until_scoped_recovery_and_blocks_late_apply(
    rig: Rig, after: bool
) -> None:
    r = rig
    backend = PausedBackend(r.journal, after=after)
    task = asyncio.create_task(r.consumer(backend).consume(r.credential, r.intent()))
    await backend.entered.wait()
    saved = r.admission()
    task.cancel()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert r.admission().state == "UNKNOWN"
    assert r.proof_count() == int(after)
    with pytest.raises(VerificationFailedError):
        r.journal.record_fake_effect(saved, lambda: None)
    recovered = r.consumer().recover(r.credential, r.lease, "CREATE")
    assert recovered.state == ("APPLIED" if after else "ABORTED")
    assert r.proof_count() == int(after)


@pytest.mark.parametrize("after", [False, True])
@pytest.mark.asyncio
async def test_backend_timeout_before_or_after_fake_commit_never_retries(
    rig: Rig, after: bool
) -> None:
    r = rig

    def timeout() -> None:
        raise OperationTimeoutError()

    backend = HookBackend(
        r.journal, before=None if after else timeout, after=timeout if after else None
    )
    with pytest.raises(OperationTimeoutError):
        await r.consumer(backend).consume(r.credential, r.intent())
    assert r.admission().state == "UNKNOWN" and r.proof_count() == int(after)
    assert r.consumer().recover(r.credential, r.lease, "CREATE").state == (
        "APPLIED" if after else "ABORTED"
    )


@pytest.mark.parametrize(
    "change",
    [
        {"tenant_id": "foreign"},
        {"service_id": "foreign"},
        {"scopes": ("launcher:run",)},
        {"policy_version": "obsolete"},
    ],
)
def test_recovery_requires_fresh_same_owner_cleanup_authority(
    rig: Rig, change: dict[str, object]
) -> None:
    r = rig
    admit(r, r.intent())
    identity = BridgeIdentity.model_validate(r.identity.model_dump() | change)
    r.auth.replace((MockBridgeCredential(secret=r.credential, identity=identity),))
    with pytest.raises(ForbiddenError):
        r.consumer().recover(r.credential, r.lease, "CREATE")
    assert r.admission().state == "ADMITTED" and r.proof_count() == 0


def test_cleanup_without_run_grant_settles_local_fact_but_cannot_restore_token_or_run(
    rig: Rig,
) -> None:
    r = rig
    admit(r, r.intent())
    r.policy.replace(BridgePolicyConfig(policy_version="v1"))
    with pytest.raises(ForbiddenError):
        r.consumer().recover(
            r.credential, r.lease.model_copy(update={"ownership_token": uuid4().hex}), "CREATE"
        )
    assert r.consumer().recover(r.credential, r.lease, "CREATE").state == "ABORTED"
    assert r.proof_count() == 0


@pytest.mark.asyncio
async def test_outer_deadline_stops_stalled_backend_without_a_fake_effect(rig: Rig) -> None:
    r = rig
    backend = PausedBackend(r.journal, after=False)
    with pytest.raises(OperationTimeoutError):
        await r.consumer(backend, timeout=0.03).consume(r.credential, r.intent())
    # The deadline includes synchronous admission I/O. Slow storage may consume it
    # before the scheduling point; no stage is assumed reached in a 30ms budget.
    assert r.proof_count() == 0
    count = r.journal._connection.execute("SELECT count(*) FROM effect_admissions").fetchone()[0]
    if count:
        assert r.admission().state in {"ABORTED", "UNKNOWN"}
        assert r.consumer().recover(r.credential, r.lease, "CREATE").state == "ABORTED"


@pytest.mark.parametrize(
    "field,value",
    [
        ("plan_checksum", "f" * 64),
        ("resource_id", "f" * 32),
        ("writer_fence", 99),
        ("runtime_instance_id", "f" * 32),
    ],
)
@pytest.mark.asyncio
async def test_backend_reply_cannot_retarget_durable_outcome(
    rig: Rig, field: str, value: object
) -> None:
    r = rig

    class RetargetBackend(SQLiteFakeEffectBackend):
        async def apply(
            self, admission: EffectAdmission, authorize: AuthorityCheck
        ) -> FakeEffectReceipt:
            receipt = await super().apply(admission, authorize)
            return receipt.model_copy(update={field: value})

    with pytest.raises(VerificationFailedError):
        await r.consumer(RetargetBackend(r.journal)).consume(r.credential, r.intent())
    assert r.admission().state == "UNKNOWN" and r.proof_count() == 1
    recovered = r.consumer().recover(r.credential, r.lease, "CREATE")
    assert recovered.outcome is not None and getattr(recovered.outcome, field) != value


@pytest.mark.parametrize("point", ["before", "after"])
@pytest.mark.asyncio
async def test_disconnect_never_reports_absence_or_replays_an_ambiguous_effect(
    rig: Rig, point: str
) -> None:
    r = rig

    def disconnect() -> None:
        raise OSError("private synthetic backend disconnect")

    backend = HookBackend(
        r.journal,
        before=disconnect if point == "before" else None,
        after=disconnect if point == "after" else None,
    )
    with pytest.raises(ProviderUnavailableError) as error:
        await r.consumer(backend).consume(r.credential, r.intent())
    assert "private" not in str(error.value)
    assert r.admission().state == "UNKNOWN"
    assert r.proof_count() == int(point == "after")
    r.reopen()
    assert r.consumer().recover(r.credential, r.lease, "CREATE").state == (
        "APPLIED" if point == "after" else "ABORTED"
    )


@pytest.mark.asyncio
async def test_start_requires_the_exact_registered_synthetic_create_resource(rig: Rig) -> None:
    r = rig
    created = await r.consumer().consume(r.credential, r.intent())
    assert created.outcome is not None
    r.observer.state, r.observer.resource_id, r.observer.creation_settled = (
        "CREATED",
        uuid4().hex,
        True,
    )
    known = r.bridge.confirm(r.credential, r.lease, revision=1)
    start = r.bridge.prepare_start(r.credential, r.lease, revision=known.revision)
    with pytest.raises(VerificationFailedError):
        await r.consumer().consume(r.credential, start)
    assert r.proof_count() == 1


@pytest.mark.parametrize(
    "fault", ["missing-event", "bad-admission", "bad-proof", "bad-meta", "orphan"]
)
@pytest.mark.asyncio
async def test_corrupt_effect_storage_cannot_be_accepted_during_takeover(
    rig: Rig, fault: str
) -> None:
    r = rig
    await r.consumer().consume(r.credential, r.intent())
    con = r.journal._connection
    if fault == "missing-event":
        con.execute("DELETE FROM effect_events")
    elif fault == "bad-admission":
        con.execute("UPDATE effect_admissions SET checksum=?", ("f" * 64,))
    elif fault == "bad-proof":
        con.execute("UPDATE fake_effect_receipts SET checksum=?", ("f" * 64,))
    elif fault == "bad-meta":
        con.execute("UPDATE effect_meta SET store_id=?", (uuid4().hex,))
    else:
        con.execute("PRAGMA foreign_keys=OFF")
        con.execute("DELETE FROM effect_admissions")
        con.execute("PRAGMA foreign_keys=ON")
    fence = con.execute("SELECT fence FROM journal_meta").fetchone()[0]
    with pytest.raises(VerificationFailedError):
        r.journal.claim()
    assert con.execute("SELECT fence FROM journal_meta").fetchone()[0] == fence


@pytest.mark.asyncio
async def test_admission_event_failure_rolls_back_both_and_never_contacts_backend(rig: Rig) -> None:
    r = rig
    intent = r.intent()
    r.journal._connection.execute(
        "CREATE TRIGGER fail_effect_event BEFORE INSERT ON effect_events "
        "BEGIN SELECT RAISE(FAIL,'private audit'); END"
    )
    with pytest.raises(VerificationFailedError):
        await r.consumer().consume(r.credential, intent)
    assert (
        r.journal._connection.execute("SELECT count(*) FROM effect_admissions").fetchone()[0] == 0
    )
    assert r.proof_count() == 0


def test_historical_or_missing_effect_store_is_not_silently_migrated(tmp_path: Path) -> None:
    path = tmp_path / "legacy.sqlite3"
    journal = SQLiteOwnershipJournal(path, create=True)
    pin = journal.store_id
    journal.close()
    with pytest.raises(ProviderUnavailableError):
        SQLiteFakeEffectJournal(path, expected_store_id=pin)
    con = sqlite3.connect(path)
    try:
        assert (
            con.execute("SELECT count(*) FROM sqlite_master WHERE name='effect_meta'").fetchone()[0]
            == 0
        )
    finally:
        con.close()
    with pytest.raises(ProviderUnavailableError):
        SQLiteFakeEffectJournal(tmp_path / "missing.sqlite3", expected_store_id=pin)
    assert not (tmp_path / "missing.sqlite3").exists()


def test_non_synthetic_backend_is_rejected(rig: Rig) -> None:
    backend = SQLiteFakeEffectBackend(rig.journal)
    backend.mode = "live"  # type: ignore[assignment]
    with pytest.raises(InvalidInputError):
        rig.consumer(backend)


class UncertainConnection:
    """Inject local storage acknowledgement faults, never terminate the host process."""

    def __init__(
        self, connection: sqlite3.Connection, stage: str, *, rollback: bool = False
    ) -> None:
        self.real, self.stage, self.rollback = connection, stage, rollback
        self.armed, self.fired = False, False

    @property
    def in_transaction(self) -> bool:
        return self.real.in_transaction

    def execute(self, sql: str, parameters: tuple[object, ...] = ()) -> sqlite3.Cursor:
        if (
            (self.stage == "admit" and sql.startswith("INSERT INTO effect_admissions"))
            or (self.stage == "backend" and sql.startswith("INSERT INTO fake_effect_receipts"))
            or (
                self.stage == "outcome"
                and sql.startswith("UPDATE effect_admissions")
                and isinstance(parameters[0], str)
                and '"state":"APPLIED"' in parameters[0]
            )
        ):
            self.armed = True
        if self.armed and not self.fired and sql == ("ROLLBACK" if self.rollback else "COMMIT"):
            self.fired = True
            if not self.rollback:
                self.real.execute(sql)
            raise sqlite3.OperationalError("private uncertain storage acknowledgement")
        return self.real.execute(sql, parameters)

    def close(self) -> None:
        self.real.close()


@pytest.mark.parametrize("stage", ["admit", "backend", "outcome"])
@pytest.mark.asyncio
async def test_uncertain_commit_retires_storage_and_recovers_fact_without_replay(
    rig: Rig, stage: str
) -> None:
    r = rig
    intent = r.intent()
    r.journal._connection = UncertainConnection(r.journal._connection, stage)  # type: ignore[assignment]
    with pytest.raises(ProviderUnavailableError) as error:
        await r.consumer().consume(r.credential, intent)
    assert "private" not in str(error.value)
    with pytest.raises(ProviderUnavailableError):
        r.journal.claim()
    r.reopen()
    recovered = r.consumer().recover(r.credential, r.lease, "CREATE")
    assert recovered.state == ("ABORTED" if stage == "admit" else "APPLIED")
    assert r.proof_count() == int(stage != "admit")


@pytest.mark.asyncio
async def test_failed_rollback_preserves_unavailable_state_until_explicit_reopen(rig: Rig) -> None:
    r = rig
    intent = r.intent()
    r.journal._connection.execute(
        "CREATE TRIGGER fail_effect_event BEFORE INSERT ON effect_events "
        "BEGIN SELECT RAISE(FAIL,'private'); END"
    )
    r.journal._connection = UncertainConnection(r.journal._connection, "admit", rollback=True)  # type: ignore[assignment]
    with pytest.raises(VerificationFailedError):
        await r.consumer().consume(r.credential, intent)
    with pytest.raises(ProviderUnavailableError):
        r.journal.claim()
    # Inspect pinned metadata on reopen; the original admission transaction did not commit.
    r.journal.close()
    journal = SQLiteFakeEffectJournal(r.path, expected_store_id=r.journal.store_id)
    try:
        assert (
            journal._connection.execute("SELECT count(*) FROM effect_admissions").fetchone()[0] == 0
        )
        assert (
            journal._connection.execute("SELECT count(*) FROM fake_effect_receipts").fetchone()[0]
            == 0
        )
    finally:
        journal.close()


@pytest.mark.parametrize("stage", ["admit", "begin", "complete"])
@pytest.mark.asyncio
async def test_consumer_rejects_shape_valid_retargeted_journal_responses(
    rig: Rig, stage: str
) -> None:
    r = rig
    if stage == "admit":
        original = r.journal.admit_effect

        def admit_wrong(
            session: JournalSession,
            intent: BridgeIntent,
            consumer_id: str,
            authorize: AuthorityCheck,
        ) -> EffectAdmission:
            return original(session, intent, consumer_id, authorize).model_copy(
                update={"consumer_id": "foreign"}
            )

        r.journal.admit_effect = admit_wrong  # type: ignore[method-assign]
    elif stage == "begin":
        original_begin = r.journal.begin_effect

        def begin_wrong(
            session: JournalSession, admission: EffectAdmission, authorize: AuthorityCheck
        ) -> EffectAdmission:
            return original_begin(session, admission, authorize).model_copy(
                update={"consumer_id": "foreign"}
            )

        r.journal.begin_effect = begin_wrong  # type: ignore[method-assign]
    else:
        original_complete = r.journal.complete_effect

        def complete_wrong(
            session: JournalSession, admission: EffectAdmission, receipt: FakeEffectReceipt
        ) -> EffectAdmission:
            return original_complete(session, admission, receipt).model_copy(
                update={"consumer_id": "foreign"}
            )

        r.journal.complete_effect = complete_wrong  # type: ignore[method-assign]
    with pytest.raises(VerificationFailedError):
        await r.consumer().consume(r.credential, r.intent())
    assert r.proof_count() == int(stage == "complete")


@pytest.mark.asyncio
async def test_second_connection_takeover_fences_inflight_old_consumer(rig: Rig) -> None:
    r = rig
    backend = PausedBackend(r.journal, after=False)
    task = asyncio.create_task(r.consumer(backend).consume(r.credential, r.intent()))
    await backend.entered.wait()
    other = SQLiteFakeEffectJournal(r.path, expected_store_id=r.journal.store_id)
    try:
        new_bridge = AuthenticatedBridgeDesign(
            journal=other,
            authenticator=r.auth,
            policy=r.policy,
            observer=r.observer,
            clock=lambda: r.now[0],
        )
        backend.release.set()
        with pytest.raises(ForbiddenError):
            await task
        assert r.proof_count() == 0
        recovery = FakeEffectConsumer(
            bridge=new_bridge,
            journal=other,
            backend=SQLiteFakeEffectBackend(other),
            config=FakeEffectConsumerConfig(consumer_id="recovery"),
        )
        assert recovery.recover(r.credential, r.lease, "CREATE").state == "ABORTED"
    finally:
        other.close()
        if not task.done():
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task


@pytest.mark.asyncio
async def test_outcome_storage_failure_keeps_applied_fact_available_to_recovery(rig: Rig) -> None:
    r = rig

    def break_outcome() -> None:
        r.journal._connection.execute(
            "CREATE TRIGGER fail_outcome BEFORE INSERT ON effect_events "
            "WHEN NEW.revision=3 BEGIN SELECT RAISE(FAIL,'private outcome'); END"
        )

    with pytest.raises(VerificationFailedError):
        await r.consumer(HookBackend(r.journal, after=break_outcome)).consume(
            r.credential, r.intent()
        )
    assert r.proof_count() == 1 and r.admission().state == "DISPATCHING"
    r.journal._connection.execute("DROP TRIGGER fail_outcome")
    assert r.consumer().recover(r.credential, r.lease, "CREATE").state == "APPLIED"


@pytest.mark.asyncio
async def test_pre_cancelled_consumer_has_no_admission_or_fake_effect(rig: Rig) -> None:
    task = asyncio.create_task(rig.consumer().consume(rig.credential, rig.intent()))
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert rig.proof_count() == 0
    assert (
        rig.journal._connection.execute("SELECT count(*) FROM effect_admissions").fetchone()[0] == 0
    )


def test_recovery_rejects_retargeted_journal_result(rig: Rig) -> None:
    r = rig
    admit(r, r.intent())
    original = r.journal.recover_effect

    def wrong(
        session: JournalSession,
        owner: OwnershipRecord,
        effect: EffectKind,
        authorize: AuthorityCheck,
    ) -> EffectAdmission:
        actual = original(session, owner, effect, authorize)
        return actual.model_copy(
            update={"ownership": actual.ownership.model_copy(update={"profile_checksum": "f" * 64})}
        )

    r.journal.recover_effect = wrong  # type: ignore[method-assign]
    with pytest.raises(VerificationFailedError):
        r.consumer().recover(r.credential, r.lease, "CREATE")
    assert r.admission().state == "ABORTED"


def test_recovery_hides_unexpected_storage_details(rig: Rig) -> None:
    r = rig
    admit(r, r.intent())

    def broken(
        session: JournalSession,
        owner: OwnershipRecord,
        effect: EffectKind,
        authorize: AuthorityCheck,
    ) -> EffectAdmission:
        raise OSError("private path and token " + r.credential.get_secret_value())

    r.journal.recover_effect = broken  # type: ignore[method-assign]
    with pytest.raises(ProviderUnavailableError) as error:
        r.consumer().recover(r.credential, r.lease, "CREATE")
    assert "private" not in str(error.value)


def test_revoke_after_recovery_commit_denies_publication_but_retains_accounting(rig: Rig) -> None:
    r = rig
    admit(r, r.intent())
    original = r.journal.recover_effect

    def revoke(
        session: JournalSession,
        owner: OwnershipRecord,
        effect: EffectKind,
        authorize: AuthorityCheck,
    ) -> EffectAdmission:
        result = original(session, owner, effect, authorize)
        r.auth.replace(())
        return result

    r.journal.recover_effect = revoke  # type: ignore[method-assign]
    with pytest.raises(ForbiddenError):
        r.consumer().recover(r.credential, r.lease, "CREATE")
    assert r.admission().state == "ABORTED" and r.proof_count() == 0


def test_false_authority_callback_is_denial_not_an_approval(rig: Rig) -> None:
    r = rig
    intent = r.intent()
    with pytest.raises(ForbiddenError):
        r.journal.admit_effect(r.bridge.session, intent, "test", lambda: False)  # type: ignore[arg-type]
    assert (
        r.journal._connection.execute("SELECT count(*) FROM effect_admissions").fetchone()[0] == 0
    )


@pytest.mark.asyncio
async def test_takeover_after_fake_apply_preserves_fact_but_fences_old_completion(rig: Rig) -> None:
    r = rig
    with pytest.raises(ForbiddenError):
        await r.consumer(HookBackend(r.journal, after=lambda: r.journal.claim())).consume(
            r.credential, r.intent()
        )
    assert r.proof_count() == 1 and r.admission().state == "DISPATCHING"
    r.bridge = r.compose_bridge()
    assert r.consumer().recover(r.credential, r.lease, "CREATE").state == "APPLIED"
    assert r.bridge.recovery_status(r.credential, r.lease.lease_id).state == "QUARANTINED"


@pytest.mark.asyncio
async def test_backend_store_cannot_silently_adopt_foreign_admission(
    rig: Rig, tmp_path: Path
) -> None:
    other = SQLiteFakeEffectJournal(tmp_path / "foreign.sqlite3", create=True)
    try:
        with pytest.raises(ForbiddenError):
            await rig.consumer(SQLiteFakeEffectBackend(other)).consume(rig.credential, rig.intent())
        assert rig.proof_count() == 0 and rig.admission().state == "UNKNOWN"
        assert (
            other._connection.execute("SELECT count(*) FROM fake_effect_receipts").fetchone()[0]
            == 0
        )
    finally:
        other.close()


def test_caller_cannot_invent_applied_outcome_without_durable_backend_receipt(rig: Rig) -> None:
    r = rig
    intent = r.intent()
    a = begin(r, intent, admit(r, intent))
    fabricated = FakeEffectReceipt(
        effect_id=a.effect_id,
        effect="CREATE",
        store_id=a.session.store_id,
        lease_id=r.lease.lease_id,
        runtime_instance_id=r.lease.runtime_instance_id,
        plan_checksum=r.plan.checksum,
        writer_fence=a.session.fence,
        ownership_revision=1,
        resource_id=uuid4().hex,
    )
    with pytest.raises(VerificationFailedError):
        r.journal.complete_effect(r.bridge.session, a, fabricated)
    assert r.consumer().recover(r.credential, r.lease, "CREATE").state == "ABORTED"
    with pytest.raises(VerificationFailedError):
        r.journal.record_fake_effect(a, lambda: None)
    assert r.proof_count() == 0


@pytest.mark.asyncio
async def test_storage_loss_during_cancel_does_not_replace_cancellation_or_replay(rig: Rig) -> None:
    r = rig
    backend = PausedBackend(r.journal, after=False)
    task = asyncio.create_task(r.consumer(backend).consume(r.credential, r.intent()))
    await backend.entered.wait()
    r.journal.close()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    r.reopen()
    assert r.consumer().recover(r.credential, r.lease, "CREATE").state == "ABORTED"
    assert r.proof_count() == 0


@pytest.mark.asyncio
async def test_offline_effect_smoke_reports_only_fake_recovery() -> None:
    from apps.sandbox_effects_smoke import run_smoke

    result = await run_smoke()
    assert result["recovered_outcome"] == "APPLIED" and result["ownership"] == "QUARANTINED"
    assert result["replay_blocked"] is True and result["execution"] == "disabled"
    assert result["backend"] == "synthetic-only"
    assert result["daemon_connected"] is result["code_executed"] is False
    assert result["real_backend_fencing"] == result["production_auth"] == "NOT_IMPLEMENTED"
    assert result["isolation"] == "NOT_RUN"


@pytest.mark.asyncio
async def test_retargeted_admission_id_cannot_close_a_different_execution(rig: Rig) -> None:
    r = rig
    first = r.intent()
    other_plan = r.plan.model_copy(
        update={"scope": r.plan.scope.model_copy(update={"execution_id": "other-execution"})}
    )
    r.policy.replace(
        BridgePolicyConfig(
            policy_version="v1",
            grants=(
                BridgeRunGrant(service_id="worker", tenant_id="A", plan_checksum=r.plan.checksum),
                BridgeRunGrant(
                    service_id="worker", tenant_id="A", plan_checksum=other_plan.checksum
                ),
            ),
        )
    )
    other_lease = RuntimeLease(
        runtime_instance_id=uuid4().hex,
        lease_id=uuid4().hex,
        ownership_token=uuid4().hex,
        plan_checksum=other_plan.checksum,
    )
    other = r.bridge.prepare_create(r.credential, other_plan, other_lease)
    pending = begin(r, other, admit(r, other))
    original = r.journal.admit_effect

    def retarget(
        session: JournalSession, intent: BridgeIntent, consumer_id: str, authorize: AuthorityCheck
    ) -> EffectAdmission:
        committed = original(session, intent, consumer_id, authorize)
        return committed.model_copy(update={"effect_id": pending.effect_id})

    r.journal.admit_effect = retarget  # type: ignore[method-assign]
    with pytest.raises(VerificationFailedError):
        await r.consumer().consume(r.credential, first)
    assert r.journal._effect(pending.effect_id).state == "DISPATCHING"
    assert r.proof_count() == 0
