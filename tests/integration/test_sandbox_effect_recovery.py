"""P4-08 failure/recovery regressions on local metadata and synthetic effects only."""

import asyncio
import sqlite3
from hashlib import sha256
from secrets import token_urlsafe
from types import SimpleNamespace
from uuid import uuid4

import pytest
from pydantic import SecretStr
from test_sandbox_effects import Rig, UncertainConnection, admit, begin
from test_sandbox_effects import rig as rig

from aegis.core.errors import (
    ForbiddenError,
    OperationTimeoutError,
    ProviderUnavailableError,
    VerificationFailedError,
)
from aegis.core.json import canonical_json, parse_json
from aegis.core.sandbox_bridge import BridgeIdentity, BridgeIntent, JournalSession, OwnershipRecord
from aegis.core.sandbox_effects import (
    AuthorityCheck,
    EffectAdmission,
    EffectKind,
    FakeEffectReceipt,
)
from aegis.sandbox.bridge_policy import BridgePolicyConfig
from apps.adapters.sandbox_bridge_mock import MockBridgeCredential
from apps.adapters.sandbox_effects_sqlite import SQLiteFakeEffectBackend


class SwallowedCancelBackend(SQLiteFakeEffectBackend):
    def __init__(self, r: Rig, *, after: bool) -> None:
        super().__init__(r.journal)
        self.after = after
        self.entered = asyncio.Event()

    async def apply(
        self, admission: EffectAdmission, authorize: AuthorityCheck
    ) -> FakeEffectReceipt:
        receipt = await super().apply(admission, authorize) if self.after else None
        self.entered.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            pass  # model a misbehaving async port; do not erase Task.cancelling().
        return receipt if receipt is not None else await super().apply(admission, authorize)


@pytest.mark.parametrize("after", [False, True])
@pytest.mark.asyncio
async def test_swallowed_cancellation_cannot_apply_late_or_publish_success(
    rig: Rig, after: bool
) -> None:
    r = rig
    backend = SwallowedCancelBackend(r, after=after)
    task = asyncio.create_task(r.consumer(backend).consume(r.credential, r.intent()))
    await backend.entered.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert r.proof_count() == int(after)
    assert r.consumer().recover(r.credential, r.lease, "CREATE").state == (
        "APPLIED" if after else "ABORTED"
    )


@pytest.mark.asyncio
async def test_last_synchronous_review_cannot_publish_after_deadline(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    r = rig
    consumer = r.consumer()
    loop = asyncio.get_running_loop()
    offset = [0.0]
    clock = SimpleNamespace(time=lambda: loop.time() + offset[0])
    monkeypatch.setattr("aegis.sandbox.effects.asyncio.get_running_loop", lambda: clock)
    original = consumer._review
    calls = 0

    def review(credential: object, intent: BridgeIntent) -> None:
        nonlocal calls
        original(credential, intent)  # type: ignore[arg-type]
        calls += 1
        if calls == 3:
            offset[0] = 10.0  # virtual elapsed time after the last sync authority/read path

    consumer._review = review  # type: ignore[method-assign]
    with pytest.raises(OperationTimeoutError):
        await consumer.consume(r.credential, r.intent())
    assert r.proof_count() == 1 and r.admission().state == "APPLIED"


@pytest.mark.asyncio
async def test_shape_valid_completion_without_commit_is_not_published(rig: Rig) -> None:
    r = rig

    def uncommitted(
        session: JournalSession, admission: EffectAdmission, receipt: FakeEffectReceipt
    ) -> EffectAdmission:
        return EffectAdmission.model_validate(
            admission.model_dump() | {"state": "APPLIED", "revision": 3, "outcome": receipt}
        )

    r.journal.complete_effect = uncommitted  # type: ignore[method-assign]
    with pytest.raises(VerificationFailedError):
        await r.consumer().consume(r.credential, r.intent())
    assert r.proof_count() == 1
    assert r.consumer().recover(r.credential, r.lease, "CREATE").state == "APPLIED"


@pytest.mark.parametrize("applied", [False, True])
def test_shape_valid_recovery_without_commit_is_not_published(rig: Rig, applied: bool) -> None:
    r = rig
    intent = r.intent()
    a = admit(r, intent)
    receipt = None
    if applied:
        a = begin(r, intent, a)
        receipt = r.journal.record_fake_effect(
            a, lambda: r.bridge.check_effect_authority(r.credential, intent)
        )

    def uncommitted(
        session: JournalSession,
        owner: OwnershipRecord,
        effect: EffectKind,
        authorize: AuthorityCheck,
    ) -> EffectAdmission:
        return EffectAdmission.model_validate(
            a.model_dump()
            | {
                "state": "APPLIED" if applied else "ABORTED",
                "revision": a.revision + 1,
                "outcome": receipt,
            }
        )

    r.journal.recover_effect = uncommitted  # type: ignore[method-assign]
    with pytest.raises(VerificationFailedError):
        r.consumer().recover(r.credential, r.lease, "CREATE")


def test_recovery_cannot_relabel_the_committed_effect_id(rig: Rig) -> None:
    r = rig
    admit(r, r.intent())
    original = r.journal.recover_effect

    def wrong(
        session: JournalSession,
        owner: OwnershipRecord,
        effect: EffectKind,
        authorize: AuthorityCheck,
    ) -> EffectAdmission:
        return original(session, owner, effect, authorize).model_copy(
            update={"effect_id": uuid4().hex}
        )

    r.journal.recover_effect = wrong  # type: ignore[method-assign]
    with pytest.raises(VerificationFailedError):
        r.consumer().recover(r.credential, r.lease, "CREATE")


async def prepare_start(r: Rig) -> tuple[EffectAdmission, BridgeIntent]:
    created = await r.consumer().consume(r.credential, r.intent())
    assert created.outcome is not None
    r.observer.state, r.observer.resource_id, r.observer.creation_settled = (
        "CREATED",
        created.outcome.resource_id,
        True,
    )
    known = r.bridge.confirm(r.credential, r.lease, revision=1)
    intent = r.bridge.prepare_start(r.credential, r.lease, revision=known.revision)
    return created, intent


async def start(r: Rig) -> tuple[EffectAdmission, BridgeIntent, EffectAdmission]:
    created, intent = await prepare_start(r)
    return created, intent, await r.consumer().consume(r.credential, intent)


@pytest.mark.asyncio
async def test_restored_ownership_cannot_precede_an_issued_effect_snapshot(rig: Rig) -> None:
    r = rig
    created = await r.consumer().consume(r.credential, r.intent())
    assert created.outcome is not None
    r.observer.state, r.observer.resource_id, r.observer.creation_settled = (
        "CREATED",
        created.outcome.resource_id,
        True,
    )
    known = r.bridge.confirm(r.credential, r.lease, revision=1)
    con = r.journal._connection
    saved = con.execute("SELECT * FROM ownership").fetchone()
    events = con.execute("SELECT * FROM events").fetchall()
    intent = r.bridge.prepare_start(r.credential, r.lease, revision=known.revision)
    await r.consumer().consume(r.credential, intent)
    # Model a mismatched restore: valid older ownership file rows + newer effect rows.
    with r.journal._transaction():
        con.execute(
            "UPDATE ownership SET revision=?,state=?,fence=?,body=?,checksum=?",
            tuple(saved[k] for k in ("revision", "state", "fence", "body", "checksum")),
        )
        con.execute("DELETE FROM events")
        for event in events:
            con.execute("INSERT INTO events VALUES(?,?,?)", tuple(event))
    with pytest.raises(VerificationFailedError):
        r.journal.claim()


@pytest.mark.parametrize("fault", ["typed", "unexpected", "timeout"])
@pytest.mark.asyncio
async def test_swallowed_cancel_then_backend_error_preserves_cancellation(
    rig: Rig, fault: str
) -> None:
    r = rig
    entered = asyncio.Event()

    class LateErrorBackend(SQLiteFakeEffectBackend):
        async def apply(
            self, admission: EffectAdmission, authorize: AuthorityCheck
        ) -> FakeEffectReceipt:
            entered.set()
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                if fault == "typed":
                    raise ProviderUnavailableError() from None
                if fault == "timeout":
                    raise TimeoutError("private backend timeout") from None
                raise OSError("private backend error") from None
            raise AssertionError("unreachable")

    task = asyncio.create_task(
        r.consumer(LateErrorBackend(r.journal)).consume(r.credential, r.intent())
    )
    await entered.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert r.proof_count() == 0
    assert r.consumer().recover(r.credential, r.lease, "CREATE").state == "ABORTED"


@pytest.mark.parametrize("window", ["ADMITTED", "DISPATCHING", "FAKE_APPLIED", "OUTCOME_COMMITTED"])
@pytest.mark.asyncio
async def test_start_recovery_windows_keep_create_fact_and_never_replay(
    rig: Rig, window: str
) -> None:
    r = rig
    created, intent = await prepare_start(r)
    admission = admit(r, intent)
    if window != "ADMITTED":
        admission = begin(r, intent, admission)
    applied = window in {"FAKE_APPLIED", "OUTCOME_COMMITTED"}
    if applied:
        receipt = r.journal.record_fake_effect(
            admission, lambda: r.bridge.check_effect_authority(r.credential, intent)
        )
        if window == "OUTCOME_COMMITTED":
            r.journal.complete_effect(r.bridge.session, admission, receipt)
    r.reopen()
    recovered = r.consumer().recover(r.credential, r.lease, "START")
    assert recovered.state == ("APPLIED" if applied else "ABORTED")
    assert r.proof_count() == 1 + int(applied)
    assert r.journal._effect(created.effect_id) == created
    assert r.consumer().recover(r.credential, r.lease, "START") == recovered
    assert r.bridge.recovery_status(r.credential, r.lease.lease_id).state == "QUARANTINED"
    with pytest.raises((ForbiddenError, VerificationFailedError)):
        r.journal.record_fake_effect(admission, lambda: None)


@pytest.mark.parametrize("fault", ["storage", "revoke", "cancel", "takeover"])
@pytest.mark.asyncio
async def test_publication_rechecks_authority_and_cancel_after_effect_readback(
    rig: Rig, fault: str
) -> None:
    r = rig
    original = r.journal.load_effect

    def load(
        session: JournalSession, owner: OwnershipRecord, effect: EffectKind
    ) -> EffectAdmission:
        actual = original(session, owner, effect)
        if fault == "storage":
            raise OSError("private readback fault")
        if fault == "revoke":
            r.auth.replace(())
        if fault == "takeover":
            r.journal.claim()
        if fault == "cancel":
            task = asyncio.current_task()
            assert task is not None
            task.cancel()
        return actual

    r.journal.load_effect = load  # type: ignore[method-assign]
    task = asyncio.create_task(r.consumer().consume(r.credential, r.intent()))
    expected = {
        "storage": ProviderUnavailableError,
        "revoke": ForbiddenError,
        "cancel": asyncio.CancelledError,
        "takeover": ForbiddenError,
    }[fault]
    with pytest.raises(expected):
        await task
    assert r.proof_count() == 1 and r.admission().state == "APPLIED"


@pytest.mark.parametrize("fault", ["storage", "revoke", "takeover"])
def test_recovery_readback_failure_denies_result_and_keeps_terminal_fact(
    rig: Rig, fault: str
) -> None:
    r = rig
    admit(r, r.intent())
    original = r.journal.load_effect

    def load(
        session: JournalSession, owner: OwnershipRecord, effect: EffectKind
    ) -> EffectAdmission:
        actual = original(session, owner, effect)
        if fault == "storage":
            raise OSError("private recovery readback")
        if fault == "revoke":
            r.auth.replace(())
        if fault == "takeover":
            r.journal.claim()
        return actual

    r.journal.load_effect = load  # type: ignore[method-assign]
    with pytest.raises(ProviderUnavailableError if fault == "storage" else ForbiddenError):
        r.consumer().recover(r.credential, r.lease, "CREATE")
    assert r.admission().state == "ABORTED" and r.proof_count() == 0


@pytest.mark.parametrize("field", ["tenant_id", "service_id", "plan_checksum"])
def test_readback_is_bound_to_exact_current_owner_context(rig: Rig, field: str) -> None:
    r = rig
    intent = r.intent()
    a = admit(r, intent)
    changed = intent.record.model_copy(
        update={field: "foreign" if field != "plan_checksum" else "f" * 64}
    )
    with pytest.raises((ForbiddenError, VerificationFailedError)):
        r.journal.load_effect(r.bridge.session, changed, "CREATE")
    assert r.journal.load_effect(r.bridge.session, intent.record, "CREATE") == a


@pytest.mark.asyncio
async def test_run_only_credential_can_publish_without_cleanup_scope(rig: Rig) -> None:
    r = rig
    identity = BridgeIdentity.model_validate(
        r.identity.model_dump() | {"scopes": ("launcher:run",)}
    )
    r.auth.replace((MockBridgeCredential(secret=r.credential, identity=identity),))
    applied = await r.consumer().consume(r.credential, r.intent())
    assert applied.state == "APPLIED" and r.proof_count() == 1
    with pytest.raises(ForbiddenError):
        r.consumer().recover(r.credential, r.lease, "CREATE")


@pytest.mark.asyncio
async def test_denied_start_without_any_create_receipt_can_still_be_closed(rig: Rig) -> None:
    r = rig
    r.intent()
    r.observer.state, r.observer.resource_id, r.observer.creation_settled = (
        "CREATED",
        uuid4().hex,
        True,
    )
    known = r.bridge.confirm(r.credential, r.lease, revision=1)
    intent = r.bridge.prepare_start(r.credential, r.lease, revision=known.revision)
    with pytest.raises(ForbiddenError):
        await r.consumer().consume(r.credential, intent)
    assert r.proof_count() == 0
    r.reopen()
    assert r.consumer().recover(r.credential, r.lease, "START").state == "ABORTED"


class RecoveryCommitFault(UncertainConnection):
    def execute(self, sql: str, parameters: tuple[object, ...] = ()) -> sqlite3.Cursor:
        if sql.startswith("UPDATE effect_admissions"):
            self.armed = True
        return super().execute(sql, parameters)


@pytest.mark.parametrize("applied", [False, True])
def test_lost_recovery_commit_ack_requires_reopen_without_repeating_effect(
    rig: Rig, applied: bool
) -> None:
    r = rig
    intent = r.intent()
    admission = admit(r, intent)
    if applied:
        admission = begin(r, intent, admission)
        r.journal.record_fake_effect(
            admission, lambda: r.bridge.check_effect_authority(r.credential, intent)
        )
    r.journal._connection = RecoveryCommitFault(r.journal._connection, "recovery")  # type: ignore[assignment]
    with pytest.raises(ProviderUnavailableError):
        r.consumer().recover(r.credential, r.lease, "CREATE")
    with pytest.raises(ProviderUnavailableError):
        r.journal.claim()
    r.reopen()
    assert r.consumer().recover(r.credential, r.lease, "CREATE").state == (
        "APPLIED" if applied else "ABORTED"
    )
    assert r.proof_count() == int(applied)


@pytest.mark.parametrize("field", ["state", "writer_fence"])
@pytest.mark.asyncio
async def test_issued_snapshot_must_match_its_ownership_history(rig: Rig, field: str) -> None:
    r = rig
    _, intent, _ = await start(r)
    if field == "state":
        r.observer.state = "RUNNING"
        r.bridge.confirm(r.credential, r.lease, revision=intent.record.revision)
    else:
        r.journal.claim()
    con = r.journal._connection
    row = con.execute(
        "SELECT sequence,body FROM events ORDER BY sequence LIMIT 1 OFFSET 2"
    ).fetchone()
    data = parse_json(row["body"])
    assert isinstance(data, dict)
    data[field] = "CREATED" if field == "state" else 2
    con.execute(
        "UPDATE events SET body=? WHERE sequence=?", (canonical_json(data), row["sequence"])
    )
    with pytest.raises(VerificationFailedError):
        r.journal.claim()


@pytest.mark.parametrize("state", ["DISPATCHING", "UNKNOWN", "APPLIED"])
@pytest.mark.asyncio
async def test_observed_start_cannot_survive_without_its_create_evidence(
    rig: Rig, state: str
) -> None:
    r = rig
    created, intent = await prepare_start(r)
    admission = begin(r, intent, admit(r, intent))
    receipt = r.journal.record_fake_effect(
        admission, lambda: r.bridge.check_effect_authority(r.credential, intent)
    )
    if state == "UNKNOWN":
        r.journal.abandon_effect(r.bridge.session, admission)
    if state == "APPLIED":
        r.journal.complete_effect(r.bridge.session, admission, receipt)
    con = r.journal._connection
    with r.journal._transaction():
        con.execute("DELETE FROM fake_effect_receipts WHERE effect_id=?", (created.effect_id,))
        con.execute("DELETE FROM effect_events WHERE effect_id=?", (created.effect_id,))
        con.execute("DELETE FROM effect_admissions WHERE effect_id=?", (created.effect_id,))
    with pytest.raises(VerificationFailedError):
        r.journal.claim()


@pytest.mark.asyncio
async def test_lost_begin_commit_ack_keeps_dispatch_marker_until_pinned_recovery(rig: Rig) -> None:
    r = rig

    class BeginCommitFault(UncertainConnection):
        def execute(self, sql: str, parameters: tuple[object, ...] = ()) -> sqlite3.Cursor:
            if (
                sql.startswith("UPDATE effect_admissions")
                and isinstance(parameters[0], str)
                and '"state":"DISPATCHING"' in parameters[0]
            ):
                self.armed = True
            return super().execute(sql, parameters)

    r.journal._connection = BeginCommitFault(r.journal._connection, "begin")  # type: ignore[assignment]
    with pytest.raises(ProviderUnavailableError):
        await r.consumer().consume(r.credential, r.intent())
    with pytest.raises(ProviderUnavailableError):
        r.journal.claim()
    r.reopen()
    assert r.admission().state == "DISPATCHING" and r.proof_count() == 0
    assert r.consumer().recover(r.credential, r.lease, "CREATE").state == "ABORTED"


@pytest.mark.asyncio
async def test_readback_commit_ack_failure_does_not_publish_or_lose_applied_fact(rig: Rig) -> None:
    r = rig
    original = r.journal.complete_effect

    def complete(
        session: JournalSession, admission: EffectAdmission, receipt: FakeEffectReceipt
    ) -> EffectAdmission:
        actual = original(session, admission, receipt)
        faulty = UncertainConnection(r.journal._connection, "readback")
        faulty.armed = True
        r.journal._connection = faulty  # type: ignore[assignment]
        return actual

    r.journal.complete_effect = complete  # type: ignore[method-assign]
    with pytest.raises(ProviderUnavailableError):
        await r.consumer().consume(r.credential, r.intent())
    with pytest.raises(ProviderUnavailableError):
        r.journal.claim()
    r.reopen()
    assert r.proof_count() == 1
    assert r.consumer().recover(r.credential, r.lease, "CREATE").state == "APPLIED"


@pytest.mark.asyncio
async def test_rotated_cleanup_only_identity_can_recover_start_fact_after_takeover(
    rig: Rig,
) -> None:
    r = rig
    created, intent = await prepare_start(r)
    admission = begin(r, intent, admit(r, intent))
    r.journal.record_fake_effect(
        admission, lambda: r.bridge.check_effect_authority(r.credential, intent)
    )
    r.reopen()
    credential = SecretStr(token_urlsafe(32))
    identity = BridgeIdentity.model_validate(
        r.identity.model_dump()
        | {
            "credential_id": "rotated",
            "scopes": ("launcher:cleanup",),
        }
    )
    r.auth.replace((MockBridgeCredential(secret=credential, identity=identity),))
    r.policy.replace(BridgePolicyConfig(policy_version="v1"))
    recovered = r.consumer().recover(credential, r.lease, "START")
    assert recovered.state == "APPLIED" and recovered.outcome is not None
    assert (
        created.outcome is not None and recovered.outcome.resource_id == created.outcome.resource_id
    )
    assert r.bridge.recovery_status(credential, r.lease.lease_id).state == "QUARANTINED"
    with pytest.raises(ForbiddenError):
        await r.consumer().consume(credential, intent)
    assert r.proof_count() == 2


@pytest.mark.asyncio
async def test_create_start_resource_history_cannot_be_restored_inconsistently(rig: Rig) -> None:
    r = rig
    created, _, _ = await start(r)
    assert created.outcome is not None
    changed = created.outcome.model_copy(update={"resource_id": uuid4().hex})
    revised = created.model_copy(update={"outcome": changed})
    body = canonical_json(revised.model_dump(mode="json"))
    proof = canonical_json(changed.model_dump(mode="json"))
    with r.journal._transaction() as con:
        con.execute(
            "UPDATE effect_admissions SET body=?,checksum=? WHERE effect_id=?",
            (body, sha256(body.encode()).hexdigest(), created.effect_id),
        )
        con.execute(
            "UPDATE effect_events SET body=?,checksum=? WHERE effect_id=? AND revision=?",
            (body, sha256(body.encode()).hexdigest(), created.effect_id, created.revision),
        )
        con.execute(
            "UPDATE fake_effect_receipts SET body=?,checksum=? WHERE effect_id=?",
            (proof, sha256(proof.encode()).hexdigest(), created.effect_id),
        )
    with pytest.raises(VerificationFailedError):
        r.journal.claim()
