"""Independent backend regressions on separate local files; no daemon or submitted code."""

import asyncio
import sqlite3
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from pathlib import Path
from secrets import token_urlsafe
from threading import Barrier
from types import SimpleNamespace
from uuid import uuid4

import pytest
from pydantic import SecretStr

from aegis.core.errors import (
    BudgetExceededError,
    ForbiddenError,
    InvalidInputError,
    OperationTimeoutError,
    ProviderUnavailableError,
    VerificationFailedError,
)
from aegis.core.json import canonical_json
from aegis.core.sandbox_backend import (
    BackendFence,
    BackendObservation,
    BackendRecord,
    IndependentBackendConfig,
)
from aegis.core.sandbox_bridge import BridgeIdentity, BridgeIntent, JournalSession
from aegis.core.sandbox_effects import AuthorityCheck, EffectAdmission, FakeEffectConsumerConfig
from aegis.core.sandbox_launcher import SandboxLaunchPlan
from aegis.core.sandbox_runtime import RuntimeLease
from aegis.sandbox.bridge import AuthenticatedBridgeDesign
from aegis.sandbox.bridge_policy import BridgePolicyConfig, BridgeRunGrant, InMemoryBridgePolicy
from aegis.sandbox.independent_effects import IndependentFakeEffectConsumer
from aegis.sandbox.planning import SandboxPlanner
from apps.adapters.sandbox_backend_sqlite import SQLiteIndependentFakeBackend
from apps.adapters.sandbox_bridge_mock import (
    MockBridgeAuthenticator,
    MockBridgeCredential,
    MockOwnershipObserver,
)
from apps.adapters.sandbox_independent_journal import SQLiteIndependentEffectJournal
from apps.sandbox_independent_effects import compose_independent_effects
from apps.sandbox_runtime_smoke import mock_design
from apps.sandbox_smoke import demo_policy, demo_principal, demo_spec


@dataclass
class Pair:
    journal_path: Path
    backend_path: Path
    journal: SQLiteIndependentEffectJournal
    backend: SQLiteIndependentFakeBackend
    backend_id: str
    journal_id: str
    bridge: AuthenticatedBridgeDesign
    fence: BackendFence
    auth: MockBridgeAuthenticator
    policy: InMemoryBridgePolicy
    observer: MockOwnershipObserver
    credential: SecretStr
    identity: BridgeIdentity
    plan: SandboxLaunchPlan
    lease: RuntimeLease
    now: list[datetime]

    def consumer(self) -> IndependentFakeEffectConsumer:
        return IndependentFakeEffectConsumer(
            bridge=self.bridge,
            journal=self.journal,
            backend=self.backend,
            fence=self.fence,
            config=FakeEffectConsumerConfig(consumer_id="test"),
        )

    def compose(self) -> None:
        composition = compose_independent_effects(
            journal=self.journal,
            backend=self.backend,
            authenticator=self.auth,
            policy=self.policy,
            observer=self.observer,
            clock=lambda: self.now[0],
            config=FakeEffectConsumerConfig(consumer_id="test"),
        )
        self.bridge, self.fence = composition.bridge, composition.fence

    def intent(self) -> BridgeIntent:
        return self.bridge.prepare_create(self.credential, self.plan, self.lease)

    def prepare(self, intent: BridgeIntent) -> EffectAdmission:
        def authorize() -> None:
            self.bridge.check_effect_authority(self.credential, intent)

        admitted = self.journal.admit_effect(self.bridge.session, intent, "test", authorize)
        return self.journal.begin_effect(self.bridge.session, admitted, authorize)

    def register(self, admission: EffectAdmission) -> BackendRecord:
        return self.backend.register(
            self.credential, self.fence, self.lease, admission, lambda: None
        )

    def lookup(self, effect: str = "CREATE") -> BackendObservation:
        return self.backend.lookup(self.credential, self.fence, self.lease, effect)  # type: ignore[arg-type]

    def count(self) -> int:
        return int(
            self.backend._connection.execute("SELECT count(*) FROM backend_outcomes").fetchone()[0]
        )

    def restore_auth(self) -> None:
        self.auth.replace((MockBridgeCredential(secret=self.credential, identity=self.identity),))

    def reopen_backend(self) -> None:
        self.backend.close()
        self.backend = SQLiteIndependentFakeBackend(
            self.backend_path,
            backend_id=self.backend_id,
            journal_store_id=self.journal_id,
            authenticator=self.auth,
            policy=self.policy,
            clock=lambda: self.now[0],
        )

    def reopen(self) -> None:
        self.journal.close()
        self.reopen_backend()
        self.journal = SQLiteIndependentEffectJournal(
            self.journal_path, backend_id=self.backend_id, expected_store_id=self.journal_id
        )
        self.compose()


@pytest.fixture
def pair(tmp_path: Path, request: pytest.FixtureRequest) -> Iterator[Pair]:
    now = [datetime(2026, 12, 1, tzinfo=UTC)]
    plan = SandboxPlanner(mock_design().profile, policy=demo_policy()).plan(
        demo_spec(), (), demo_principal()
    )
    identity = BridgeIdentity(
        service_id="worker",
        tenant_id="A",
        credential_id="fixture",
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
    backend_id = uuid4().hex
    journal_path, backend_path = tmp_path / "ownership.sqlite3", tmp_path / "backend.sqlite3"
    journal = SQLiteIndependentEffectJournal(journal_path, backend_id=backend_id, create=True)
    backend = SQLiteIndependentFakeBackend(
        backend_path,
        backend_id=backend_id,
        journal_store_id=journal.store_id,
        authenticator=auth,
        policy=policy,
        clock=lambda: now[0],
        create=True,
        config=getattr(request, "param", None),
    )
    composition = compose_independent_effects(
        journal=journal,
        backend=backend,
        authenticator=auth,
        policy=policy,
        observer=observer,
        clock=lambda: now[0],
        config=FakeEffectConsumerConfig(consumer_id="test"),
    )
    lease = RuntimeLease(
        runtime_instance_id=uuid4().hex,
        lease_id=uuid4().hex,
        ownership_token=uuid4().hex,
        plan_checksum=plan.checksum,
    )
    p = Pair(
        journal_path,
        backend_path,
        journal,
        backend,
        backend_id,
        journal.store_id,
        composition.bridge,
        composition.fence,
        auth,
        policy,
        observer,
        credential,
        identity,
        plan,
        lease,
        now,
    )
    try:
        yield p
    finally:
        p.journal.close()
        p.backend.close()


@pytest.mark.asyncio
async def test_two_store_create_start_and_receipt_copies_are_not_backend_effects(
    pair: Pair,
) -> None:
    p = pair
    created = await p.consumer().consume(p.credential, p.intent())
    assert created.backend.record is not None and created.backend.record.receipt is not None
    resource = created.backend.record.receipt.resource_id
    p.observer.state, p.observer.resource_id, p.observer.creation_settled = (
        "CREATED",
        resource,
        True,
    )
    known = p.bridge.confirm(p.credential, p.lease, revision=1)
    start = p.bridge.prepare_start(p.credential, p.lease, revision=known.revision)
    started = await p.consumer().consume(p.credential, start)
    assert started.backend.record is not None and started.backend.record.receipt is not None
    assert started.backend.record.receipt.resource_id == resource and p.count() == 2
    assert p.bridge.recovery_status(p.credential, p.lease.lease_id).state == "START_PENDING"
    assert (
        Path(p.backend._connection.execute("PRAGMA database_list").fetchone()[2]) == p.backend_path
    )
    assert (
        Path(p.journal._connection.execute("PRAGMA database_list").fetchone()[2]) == p.journal_path
    )
    for path in (p.journal_path, p.backend_path):
        raw = path.read_bytes()
        assert p.credential.get_secret_value().encode() not in raw
        assert p.lease.ownership_token.encode() not in raw and demo_spec().code.encode() not in raw


@pytest.mark.parametrize("failure", ["closed", "corrupt"])
@pytest.mark.asyncio
async def test_lookup_survives_journal_unavailability_and_backend_only_restart(
    pair: Pair, failure: str
) -> None:
    p = pair
    await p.consumer().consume(p.credential, p.intent())
    consumer = p.consumer()
    p.journal.close()
    if failure == "corrupt":
        p.journal_path.write_bytes(b"invalid ownership metadata")
    assert consumer.lookup(p.credential, p.lease, "CREATE").state == "APPLIED"
    p.reopen_backend()
    sealed = p.backend.quiesce()
    assert p.backend.lookup(p.credential, sealed, p.lease, "CREATE").state == "APPLIED"
    assert sealed.phase == "SEALED" and sealed.epoch > p.fence.epoch and p.count() == 1


def test_unknown_is_not_absence_and_local_journal_cannot_invent_abort(pair: Pair) -> None:
    p = pair
    admission = p.prepare(p.intent())
    unknown = p.lookup()
    assert unknown.state == "UNKNOWN" and unknown.record is None
    with pytest.raises(VerificationFailedError):
        p.journal.acknowledge_backend(p.bridge.session, admission.ownership, admission, unknown)
    with pytest.raises(ForbiddenError):
        p.journal.recover_effect(p.bridge.session, admission.ownership, "CREATE", lambda: None)
    with pytest.raises(ForbiddenError):
        p.journal.record_fake_effect(admission, lambda: None)
    p.journal.abandon_effect(p.bridge.session, admission)
    pending = p.journal.load_effect(p.bridge.session, admission.ownership, "CREATE")
    assert pending.state == "UNKNOWN"
    closed = p.consumer().recover(p.credential, p.lease, "CREATE")
    assert closed.backend.state == closed.journal.state == "ABORTED"
    with pytest.raises(VerificationFailedError):
        p.register(admission)
    assert p.count() == 0


@pytest.mark.parametrize(
    "window", ["ADMITTED", "DISPATCHING", "REGISTERED", "APPLIED", "ACKNOWLEDGED"]
)
@pytest.mark.asyncio
async def test_independent_crash_windows_preserve_facts_without_replay(
    pair: Pair, window: str
) -> None:
    p = pair
    intent = p.intent()
    admitted = p.journal.admit_effect(
        p.bridge.session,
        intent,
        "test",
        lambda: p.bridge.check_effect_authority(p.credential, intent),
    )
    admission = admitted
    if window != "ADMITTED":
        admission = p.journal.begin_effect(p.bridge.session, admitted, lambda: None)
    if window in {"REGISTERED", "APPLIED", "ACKNOWLEDGED"}:
        ticket = p.register(admission)
        if window in {"APPLIED", "ACKNOWLEDGED"}:
            proof = await p.backend.apply(p.credential, p.fence, p.lease, ticket, lambda: None)
            if window == "ACKNOWLEDGED":
                p.journal.acknowledge_backend(p.bridge.session, intent.record, admission, proof)
    p.reopen()
    recovered = p.consumer().recover(p.credential, p.lease, "CREATE")
    applied = window in {"APPLIED", "ACKNOWLEDGED"}
    assert recovered.journal.state == ("APPLIED" if applied else "ABORTED")
    assert p.count() == int(applied)
    assert p.consumer().recover(p.credential, p.lease, "CREATE").journal == recovered.journal
    with pytest.raises((ForbiddenError, VerificationFailedError)):
        await p.consumer().consume(p.credential, intent)


@pytest.mark.parametrize("window", ["sealed", "journal-claimed", "activated"])
@pytest.mark.asyncio
async def test_backend_first_takeover_fences_old_ticket_at_every_boundary(
    pair: Pair, window: str
) -> None:
    p = pair
    admission = p.prepare(p.intent())
    ticket = p.register(admission)
    old = p.fence
    sealed = p.backend.quiesce()
    current = sealed
    if window != "sealed":
        bridge = AuthenticatedBridgeDesign(
            journal=p.journal,
            authenticator=p.auth,
            policy=p.policy,
            observer=p.observer,
            clock=lambda: p.now[0],
        )
        if window == "activated":
            current = p.backend.activate(sealed, bridge.session)
    with pytest.raises(ForbiddenError):
        await p.backend.apply(p.credential, old, p.lease, ticket, lambda: None)
    assert p.backend.lookup(p.credential, current, p.lease, "CREATE").state == "ABORTED"
    assert p.count() == 0


def test_failed_backend_quiescence_never_advances_ownership_fence(pair: Pair) -> None:
    p = pair
    before = p.journal._connection.execute("SELECT fence FROM journal_meta").fetchone()[0]

    def unavailable() -> BackendFence:
        raise ProviderUnavailableError()

    p.backend.quiesce = unavailable  # type: ignore[method-assign]
    with pytest.raises(ProviderUnavailableError):
        p.compose()
    assert p.journal._connection.execute("SELECT fence FROM journal_meta").fetchone()[0] == before


def test_backend_rejects_lower_restored_journal_fence_and_stale_activation(pair: Pair) -> None:
    p = pair
    p.compose()
    sealed = p.backend.quiesce()
    with pytest.raises(ForbiddenError):
        p.backend.activate(sealed, JournalSession(store_id=p.journal_id, fence=1))
    next_sealed = p.backend.quiesce()
    with pytest.raises(ForbiddenError):
        p.backend.activate(sealed, p.bridge.session)
    active = p.backend.activate(next_sealed, p.bridge.session)
    assert active.epoch > sealed.epoch and active.journal_fence == p.bridge.session.fence


@pytest.mark.asyncio
async def test_backend_execution_tombstone_blocks_new_ids_after_journal_restore(pair: Pair) -> None:
    p = pair
    result = await p.consumer().consume(p.credential, p.intent())
    p.compose()
    new_lease = p.lease.model_copy(
        update={
            "lease_id": uuid4().hex,
            "runtime_instance_id": uuid4().hex,
            "ownership_token": uuid4().hex,
        }
    )
    owner = result.journal.ownership.model_copy(
        update={
            "lease_id": new_lease.lease_id,
            "runtime_instance_id": new_lease.runtime_instance_id,
            "token_digest": sha256(new_lease.ownership_token.encode()).hexdigest(),
            "writer_fence": p.bridge.session.fence,
        }
    )
    fabricated = EffectAdmission(
        effect_id=uuid4().hex,
        effect="CREATE",
        consumer_id="restored",
        session=p.bridge.session,
        ownership=owner,
        state="DISPATCHING",
        revision=2,
    )
    # Models a coordinator restoring lost journal identity, not authenticated real recovery.
    with pytest.raises(VerificationFailedError):
        p.backend.register(p.credential, p.fence, new_lease, fabricated, lambda: None)
    assert p.lookup().state == "APPLIED" and p.count() == 1


@pytest.mark.asyncio
async def test_duplicate_register_apply_and_consume_never_repeat_backend_effect(pair: Pair) -> None:
    p = pair
    intent = p.intent()
    admission = p.prepare(intent)
    ticket = p.register(admission)
    with pytest.raises(VerificationFailedError):
        p.register(admission)
    await p.backend.apply(p.credential, p.fence, p.lease, ticket, lambda: None)
    with pytest.raises(VerificationFailedError):
        await p.backend.apply(p.credential, p.fence, p.lease, ticket, lambda: None)
    with pytest.raises(VerificationFailedError):
        await p.consumer().consume(p.credential, intent)
    assert p.count() == 1


@pytest.mark.parametrize("after", [False, True])
@pytest.mark.asyncio
async def test_cancel_before_or_after_independent_apply_never_loses_fact(
    pair: Pair, after: bool
) -> None:
    p = pair
    original = p.backend.apply
    entered = asyncio.Event()

    async def paused(
        credential: SecretStr,
        fence: BackendFence,
        lease: RuntimeLease,
        ticket: BackendRecord,
        check: AuthorityCheck,
    ) -> BackendObservation:
        result = await original(credential, fence, lease, ticket, check) if after else None
        entered.set()
        await asyncio.Event().wait()
        assert result is not None
        return result

    p.backend.apply = paused  # type: ignore[method-assign]
    task = asyncio.create_task(p.consumer().consume(p.credential, p.intent()))
    await entered.wait()
    task.cancel()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert p.lookup().state == ("APPLIED" if after else "ABORTED")
    assert p.count() == int(after)
    assert p.consumer().recover(p.credential, p.lease, "CREATE").journal.state == (
        "APPLIED" if after else "ABORTED"
    )


@pytest.mark.parametrize("field", ["tenant_id", "service_id", "scopes", "expires_at"])
@pytest.mark.asyncio
async def test_lookup_authentication_is_current_and_independent_of_journal(
    pair: Pair, field: str
) -> None:
    p = pair
    await p.consumer().consume(p.credential, p.intent())
    p.journal.close()
    value: object = "foreign"
    if field == "scopes":
        value = ("launcher:run",)
    if field == "expires_at":
        value = p.now[0]
    identity = BridgeIdentity.model_validate(p.identity.model_dump() | {field: value})
    p.auth.replace((MockBridgeCredential(secret=p.credential, identity=identity),))
    with pytest.raises(ForbiddenError):
        p.lookup()


@pytest.mark.asyncio
async def test_wrong_token_and_missing_auth_never_become_absence(pair: Pair) -> None:
    p = pair
    await p.consumer().consume(p.credential, p.intent())
    wrong = p.lease.model_copy(update={"ownership_token": uuid4().hex})
    with pytest.raises(ForbiddenError):
        p.backend.lookup(p.credential, p.fence, wrong, "CREATE")
    p.backend.close()
    p.auth.replace(())
    with pytest.raises(ForbiddenError):
        p.lookup()  # authenticate before touching failed storage


@pytest.mark.parametrize("stage", ["register", "apply", "ack"])
@pytest.mark.asyncio
async def test_lost_reply_at_each_store_boundary_never_retries(pair: Pair, stage: str) -> None:
    p = pair
    calls = [0]
    if stage == "register":
        original = p.backend.register

        def register(
            credential: SecretStr,
            fence: BackendFence,
            lease: RuntimeLease,
            admission: EffectAdmission,
            check: AuthorityCheck,
        ) -> BackendRecord:
            calls[0] += 1
            original(credential, fence, lease, admission, check)
            raise ProviderUnavailableError()

        p.backend.register = register  # type: ignore[method-assign]
    elif stage == "apply":
        original_apply = p.backend.apply

        async def apply(
            credential: SecretStr,
            fence: BackendFence,
            lease: RuntimeLease,
            ticket: BackendRecord,
            check: AuthorityCheck,
        ) -> BackendObservation:
            calls[0] += 1
            await original_apply(credential, fence, lease, ticket, check)
            raise ProviderUnavailableError()

        p.backend.apply = apply  # type: ignore[method-assign]
    else:
        original_ack = p.journal.acknowledge_backend

        def ack(
            session: JournalSession,
            owner: object,
            admission: EffectAdmission,
            observation: BackendObservation,
        ) -> EffectAdmission:
            calls[0] += 1
            original_ack(session, owner, admission, observation)  # type: ignore[arg-type]
            raise ProviderUnavailableError()

        p.journal.acknowledge_backend = ack  # type: ignore[method-assign]
    with pytest.raises(ProviderUnavailableError):
        await p.consumer().consume(p.credential, p.intent())
    assert calls[0] == 1 and p.count() == int(stage != "register")
    if stage == "ack":
        p.journal.acknowledge_backend = original_ack  # type: ignore[method-assign]
    assert p.consumer().recover(p.credential, p.lease, "CREATE").journal.state == (
        "ABORTED" if stage == "register" else "APPLIED"
    )


@pytest.mark.parametrize("pair", [IndependentBackendConfig(max_commands=1)], indirect=True)
def test_full_backend_cannot_fabricate_absence_for_unregistered_effect(pair: Pair) -> None:
    p = pair
    admission = p.prepare(p.intent())
    p.register(admission)
    new_lease = p.lease.model_copy(
        update={
            "lease_id": uuid4().hex,
            "runtime_instance_id": uuid4().hex,
            "ownership_token": uuid4().hex,
        }
    )
    owner = admission.ownership.model_copy(
        update={
            "lease_id": new_lease.lease_id,
            "runtime_instance_id": new_lease.runtime_instance_id,
            "execution_id": "another",
            "token_digest": sha256(new_lease.ownership_token.encode()).hexdigest(),
        }
    )
    other = admission.model_copy(update={"effect_id": uuid4().hex, "ownership": owner})
    with pytest.raises(BudgetExceededError):
        p.backend.close_effect(p.credential, p.fence, new_lease, other)
    assert p.backend.lookup(p.credential, p.fence, new_lease, "CREATE").state == "UNKNOWN"
    assert p.lookup().state == "REGISTERED"


@pytest.mark.parametrize("pair", [IndependentBackendConfig(max_epochs=1)], indirect=True)
def test_exhausted_backend_epoch_does_not_claim_ownership_takeover(pair: Pair) -> None:
    p = pair
    before = p.bridge.session
    with pytest.raises(BudgetExceededError):
        p.compose()
    assert (
        p.journal._connection.execute("SELECT fence FROM journal_meta").fetchone()[0]
        == before.fence
    )


@pytest.mark.asyncio
async def test_smoke_reports_only_independent_fake_capability() -> None:
    from apps.sandbox_independent_effects import run_smoke

    result = await run_smoke()
    assert result["independent_lookup_with_journal_closed"] is True
    assert result["recovered_outcome"] == "APPLIED" and result["ownership"] == "QUARANTINED"
    assert result["backend_epoch_advanced"] is True and result["execution"] == "disabled"
    assert result["daemon_connected"] is result["code_executed"] is False
    assert result["real_backend_fencing"] == result["production_auth"] == "NOT_IMPLEMENTED"
    assert result["isolation"] == "NOT_RUN"


class BackendCommitFault:
    def __init__(self, connection: sqlite3.Connection, stage: str) -> None:
        self.real, self.stage = connection, stage
        self.armed, self.fired = stage == "lookup", False

    @property
    def in_transaction(self) -> bool:
        return self.real.in_transaction

    def execute(self, sql: str, parameters: tuple[object, ...] = ()) -> sqlite3.Cursor:
        if (
            (self.stage == "register" and sql.startswith("INSERT INTO backend_commands"))
            or (self.stage == "quiesce" and sql.startswith("UPDATE backend_meta SET epoch"))
            or (
                self.stage in {"IN_FLIGHT", "APPLIED", "ABORTED"}
                and sql.startswith("UPDATE backend_commands")
                and isinstance(parameters[0], str)
                and '"state":"' + self.stage + '"' in parameters[0]
            )
        ):
            self.armed = True
        if self.armed and not self.fired and sql == "COMMIT":
            self.fired = True
            self.real.execute(sql)
            raise sqlite3.OperationalError("private independent backend commit acknowledgement")
        return self.real.execute(sql, parameters)

    def close(self) -> None:
        self.real.close()


@pytest.mark.parametrize(
    "stage", ["register", "IN_FLIGHT", "APPLIED", "ABORTED", "lookup", "quiesce"]
)
@pytest.mark.asyncio
async def test_backend_commit_uncertainty_poisoned_until_pinned_reopen(
    pair: Pair, stage: str
) -> None:
    p = pair
    admission = p.prepare(p.intent())
    ticket = None if stage == "register" else p.register(admission)
    if stage == "lookup":
        assert ticket is not None
        await p.backend.apply(p.credential, p.fence, p.lease, ticket, lambda: None)
    p.backend._connection = BackendCommitFault(p.backend._connection, stage)  # type: ignore[assignment]
    before = p.bridge.session.fence
    with pytest.raises(ProviderUnavailableError) as error:
        if stage == "register":
            p.register(admission)
        elif stage == "ABORTED":
            p.backend.close_effect(p.credential, p.fence, p.lease, admission)
        elif stage == "lookup":
            p.lookup()
        elif stage == "quiesce":
            p.compose()
        else:
            assert ticket is not None
            await p.backend.apply(p.credential, p.fence, p.lease, ticket, lambda: None)
    assert "private" not in str(error.value)
    with pytest.raises(ProviderUnavailableError):
        p.lookup()
    if stage == "quiesce":
        assert (
            p.journal._connection.execute("SELECT fence FROM journal_meta").fetchone()[0] == before
        )
    p.reopen()
    applied = stage in {"APPLIED", "lookup"}
    assert p.consumer().recover(p.credential, p.lease, "CREATE").journal.state == (
        "APPLIED" if applied else "ABORTED"
    )
    assert p.count() == int(applied)


@pytest.mark.parametrize("fault", ["quiesce", "revoke", "cancel"])
@pytest.mark.asyncio
async def test_backend_inflight_fence_and_failure_accounting_need_no_journal(
    pair: Pair, fault: str
) -> None:
    p = pair
    admission = p.prepare(p.intent())
    ticket = p.register(admission)
    p.journal.close()
    task = asyncio.create_task(
        p.backend.apply(p.credential, p.fence, p.lease, ticket, lambda: None)
    )
    await asyncio.sleep(0)  # backend has committed IN_FLIGHT and yielded before mutation
    assert p.lookup().state == "IN_FLIGHT"
    current = p.fence
    if fault == "quiesce":
        current = p.backend.quiesce()
    elif fault == "revoke":
        p.auth.replace(())
    else:
        task.cancel()
    with pytest.raises(asyncio.CancelledError if fault == "cancel" else ForbiddenError):
        await task
    p.restore_auth()
    assert p.backend.lookup(p.credential, current, p.lease, "CREATE").state == "ABORTED"
    assert p.count() == 0


@pytest.mark.parametrize("failure", ["closed", "corrupt"])
@pytest.mark.asyncio
async def test_backend_failure_never_falls_back_to_journal_applied_cache(
    pair: Pair, failure: str
) -> None:
    p = pair
    result = await p.consumer().consume(p.credential, p.intent())
    if failure == "closed":
        p.backend.close()
    else:
        p.backend._connection.execute("UPDATE backend_outcomes SET checksum=?", ("f" * 64,))
    expected = ProviderUnavailableError if failure == "closed" else VerificationFailedError
    with pytest.raises(expected):
        p.consumer().lookup(p.credential, p.lease, "CREATE")
    with pytest.raises(expected):
        p.consumer().recover(p.credential, p.lease, "CREATE")
    assert (
        p.journal.load_effect(p.bridge.session, result.journal.ownership, "CREATE").state
        == "APPLIED"
    )


@pytest.mark.parametrize("corruption", ["events", "epoch", "identity"])
def test_backend_corruption_blocks_bootstrap_before_journal_fence(
    pair: Pair, corruption: str
) -> None:
    p = pair
    p.register(p.prepare(p.intent()))
    con = p.backend._connection
    if corruption == "events":
        con.execute("DELETE FROM backend_events")
    elif corruption == "epoch":
        con.execute("UPDATE backend_epochs SET journal_fence=0")
    else:
        con.execute("UPDATE backend_meta SET backend_id=?", (uuid4().hex,))
    before = p.bridge.session.fence
    with pytest.raises(VerificationFailedError):
        p.compose()
    assert p.journal._connection.execute("SELECT fence FROM journal_meta").fetchone()[0] == before


@pytest.mark.asyncio
async def test_contradictory_journal_abort_cache_cannot_override_backend_applied_fact(
    pair: Pair,
) -> None:
    p = pair
    result = await p.consumer().consume(p.credential, p.intent())
    assert result.backend.record is not None
    false_record = result.backend.record.model_copy(update={"state": "ABORTED", "receipt": None})
    false_proof = result.backend.model_copy(update={"state": "ABORTED", "record": false_record})
    false_ack = result.journal.model_copy(update={"state": "ABORTED", "outcome": None})
    raw = canonical_json(false_ack.model_dump(mode="json"))
    proof = canonical_json(false_proof.model_dump(mode="json"))
    with p.journal._transaction() as con:
        con.execute(
            "UPDATE effect_admissions SET body=?,checksum=?",
            (raw, sha256(raw.encode()).hexdigest()),
        )
        con.execute(
            "UPDATE effect_events SET body=?,checksum=? WHERE revision=3",
            (raw, sha256(raw.encode()).hexdigest()),
        )
        con.execute(
            "UPDATE backend_acknowledgements SET body=?,checksum=?",
            (proof, sha256(proof.encode()).hexdigest()),
        )
        con.execute("DELETE FROM fake_effect_receipts")
    with pytest.raises(VerificationFailedError):
        p.consumer().recover(p.credential, p.lease, "CREATE")
    assert p.lookup().state == "APPLIED" and p.count() == 1


@pytest.mark.asyncio
async def test_run_only_publication_and_rotated_cleanup_only_lookup(pair: Pair) -> None:
    p = pair
    identity = BridgeIdentity.model_validate(
        p.identity.model_dump() | {"scopes": ("launcher:run",)}
    )
    p.auth.replace((MockBridgeCredential(secret=p.credential, identity=identity),))
    await p.consumer().consume(p.credential, p.intent())
    with pytest.raises(ForbiddenError):
        p.lookup()
    p.restore_auth()
    p.reopen()
    credential = SecretStr(token_urlsafe(32))
    cleanup = BridgeIdentity.model_validate(
        p.identity.model_dump() | {"scopes": ("launcher:cleanup",), "credential_id": "rotated"}
    )
    p.auth.replace((MockBridgeCredential(secret=credential, identity=cleanup),))
    p.policy.replace(BridgePolicyConfig(policy_version="v1"))
    assert p.consumer().recover(credential, p.lease, "CREATE").journal.state == "APPLIED"
    p.journal.close()
    assert p.backend.lookup(credential, p.fence, p.lease, "CREATE").state == "APPLIED"


@pytest.mark.asyncio
async def test_new_backend_epoch_does_not_implicitly_adopt_old_create_resource(pair: Pair) -> None:
    p = pair
    created = await p.consumer().consume(p.credential, p.intent())
    assert created.journal.outcome is not None
    p.observer.state, p.observer.resource_id, p.observer.creation_settled = (
        "CREATED",
        created.journal.outcome.resource_id,
        True,
    )
    known = p.bridge.confirm(p.credential, p.lease, revision=1)
    intent = p.bridge.prepare_start(p.credential, p.lease, revision=known.revision)
    admission = p.prepare(intent)
    sealed = p.backend.quiesce()
    # Backend-only restart with the same journal generation is not resource adoption.
    p.fence = p.backend.activate(sealed, p.bridge.session)
    ticket = p.register(admission)
    with pytest.raises(VerificationFailedError):
        await p.backend.apply(p.credential, p.fence, p.lease, ticket, lambda: None)
    assert p.lookup("START").state == "ABORTED" and p.count() == 1


@pytest.mark.parametrize("pin", ["backend", "journal", "missing"])
def test_backend_reopen_never_resets_missing_or_foreign_authority(
    pair: Pair, tmp_path: Path, pin: str
) -> None:
    p = pair
    path = tmp_path / "missing-backend.sqlite3" if pin == "missing" else p.backend_path
    with pytest.raises(ProviderUnavailableError if pin == "missing" else VerificationFailedError):
        SQLiteIndependentFakeBackend(
            path,
            backend_id=uuid4().hex if pin == "backend" else p.backend_id,
            journal_store_id=uuid4().hex if pin == "journal" else p.journal_id,
            authenticator=p.auth,
            policy=p.policy,
            clock=lambda: p.now[0],
        )
    if pin == "missing":
        assert not path.exists()


@pytest.mark.parametrize("change", ["service", "tenant"])
@pytest.mark.asyncio
async def test_backend_execution_identity_cannot_be_replayed_by_a_new_service(
    pair: Pair, change: str
) -> None:
    p = pair
    result = await p.consumer().consume(p.credential, p.intent())
    p.compose()
    service, tenant = ("replacement", "A") if change == "service" else ("worker", "B")
    plan = p.plan.model_copy(
        update={"scope": p.plan.scope.model_copy(update={"tenant_id": tenant})}
    )
    credential = SecretStr(token_urlsafe(32))
    identity = BridgeIdentity.model_validate(
        p.identity.model_dump()
        | {"service_id": service, "tenant_id": tenant, "credential_id": "replacement"}
    )
    p.auth.replace(
        (
            MockBridgeCredential(secret=p.credential, identity=p.identity),
            MockBridgeCredential(secret=credential, identity=identity),
        )
    )
    p.policy.replace(
        BridgePolicyConfig(
            policy_version="v1",
            grants=(
                BridgeRunGrant(service_id=service, tenant_id=tenant, plan_checksum=plan.checksum),
            ),
        )
    )
    lease = RuntimeLease(
        lease_id=uuid4().hex,
        runtime_instance_id=uuid4().hex,
        ownership_token=uuid4().hex,
        plan_checksum=plan.checksum,
    )
    owner = result.journal.ownership.model_copy(
        update={
            "service_id": service,
            "tenant_id": tenant,
            "lease_id": lease.lease_id,
            "runtime_instance_id": lease.runtime_instance_id,
            "token_digest": sha256(lease.ownership_token.encode()).hexdigest(),
            "plan_checksum": plan.checksum,
            "writer_fence": p.bridge.session.fence,
        }
    )
    admission = EffectAdmission(
        effect_id=uuid4().hex,
        effect="CREATE",
        consumer_id="restored",
        session=p.bridge.session,
        ownership=owner,
        state="DISPATCHING",
        revision=2,
    )
    if change == "service":
        with pytest.raises(VerificationFailedError):
            p.backend.register(credential, p.fence, lease, admission, lambda: None)
        assert p.count() == 1
    else:
        ticket = p.backend.register(credential, p.fence, lease, admission, lambda: None)
        proof = await p.backend.apply(credential, p.fence, lease, ticket, lambda: None)
        assert proof.state == "APPLIED" and p.count() == 2
    assert p.lookup().state == "APPLIED"


def test_local_bootstrap_serializes_two_coordinators_and_fences_older_binding(pair: Pair) -> None:
    p = pair
    p.register(p.prepare(p.intent()))
    ready = Barrier(2)

    def takeover() -> tuple[JournalSession, BackendFence]:
        journal = SQLiteIndependentEffectJournal(
            p.journal_path, backend_id=p.backend_id, expected_store_id=p.journal_id
        )
        backend = SQLiteIndependentFakeBackend(
            p.backend_path,
            backend_id=p.backend_id,
            journal_store_id=p.journal_id,
            authenticator=p.auth,
            policy=p.policy,
            clock=lambda: p.now[0],
        )
        try:
            ready.wait(timeout=5)
            composition = compose_independent_effects(
                journal=journal,
                backend=backend,
                authenticator=p.auth,
                policy=p.policy,
                observer=p.observer,
                clock=lambda: p.now[0],
                config=FakeEffectConsumerConfig(consumer_id="takeover"),
            )
            return composition.bridge.session, composition.fence
        finally:
            journal.close()
            backend.close()

    with ThreadPoolExecutor(max_workers=2) as executor:
        first, second = executor.submit(takeover), executor.submit(takeover)
        results = sorted(
            (first.result(timeout=10), second.result(timeout=10)), key=lambda r: r[1].epoch
        )
    assert [f.epoch for _, f in results] == [2, 3]
    assert [s.fence for s, _ in results] == [2, 3]
    latest_session, latest_fence = results[-1]
    assert latest_fence.journal_fence == latest_session.fence
    with pytest.raises(ForbiddenError):
        p.backend.lookup(p.credential, results[0][1], p.lease, "CREATE")
    assert p.backend.lookup(p.credential, latest_fence, p.lease, "CREATE").state == "ABORTED"
    assert p.count() == 0


def test_invalid_consumer_configuration_cannot_quiesce_a_valid_backend(pair: Pair) -> None:
    p = pair
    p.register(p.prepare(p.intent()))
    with pytest.raises(InvalidInputError):
        compose_independent_effects(
            journal=p.journal,
            backend=p.backend,
            authenticator=p.auth,
            policy=p.policy,
            observer=p.observer,
            clock=lambda: p.now[0],
            config=FakeEffectConsumerConfig.model_construct(consumer_id=""),
        )
    assert p.lookup().state == "REGISTERED" and p.fence.epoch == 1
    assert p.journal._connection.execute("SELECT fence FROM journal_meta").fetchone()[0] == 1


@pytest.mark.asyncio
async def test_backend_guard_expiring_during_final_authority_check_cannot_apply(pair: Pair) -> None:
    p = pair
    ticket = p.register(p.prepare(p.intent()))
    original = p.backend._authority.authorize
    expired = [False]
    calls = [0]

    def authorize(credential: SecretStr, scope: object, owner: object, lease: RuntimeLease) -> None:
        original(credential, scope, owner, lease)  # type: ignore[arg-type]
        calls[0] += 1
        if calls[0] == 3:
            expired[0] = True  # last backend authority read before fake mutation

    p.backend._authority.authorize = authorize  # type: ignore[method-assign]

    def check() -> None:
        if expired[0]:
            raise OperationTimeoutError()

    with pytest.raises(OperationTimeoutError):
        await p.backend.apply(p.credential, p.fence, p.lease, ticket, check)
    assert p.lookup().state == "ABORTED" and p.count() == 0


@pytest.mark.asyncio
async def test_consumer_expiring_after_last_sync_authority_read_does_not_publish(
    pair: Pair, monkeypatch: pytest.MonkeyPatch
) -> None:
    p = pair
    loop = asyncio.get_running_loop()
    offset = [0.0]
    monkeypatch.setattr(
        "aegis.sandbox.independent_effects.asyncio.get_running_loop",
        lambda: SimpleNamespace(time=lambda: loop.time() + offset[0]),
    )
    original = p.bridge.check_effect_authority

    def authorize(credential: SecretStr, intent: BridgeIntent) -> None:
        original(credential, intent)
        row = p.journal._connection.execute("SELECT body FROM effect_admissions").fetchone()
        if row is not None and '"state":"APPLIED"' in row[0]:
            offset[0] = 10.0

    p.bridge.check_effect_authority = authorize  # type: ignore[method-assign]
    with pytest.raises(OperationTimeoutError):
        await p.consumer().consume(p.credential, p.intent())
    assert p.count() == 1 and p.lookup().state == "APPLIED"
