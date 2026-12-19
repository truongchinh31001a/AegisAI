"""P4-10 regressions: synthetic two-store publication/recovery, never runtime execution."""

import sqlite3
from collections.abc import Callable
from secrets import token_urlsafe
from uuid import uuid4

import pytest
from pydantic import SecretStr
from test_sandbox_independent_backend import Pair
from test_sandbox_independent_backend import pair as pair

from aegis.core.errors import ForbiddenError, ProviderUnavailableError, VerificationFailedError
from aegis.core.sandbox_backend import BackendFence, BackendObservation
from aegis.core.sandbox_bridge import BridgeIdentity, JournalSession, OwnershipRecord
from aegis.core.sandbox_effects import EffectAdmission
from aegis.core.sandbox_runtime import RuntimeLease
from aegis.sandbox.bridge_policy import BridgePolicyConfig, BridgeRunGrant
from apps.adapters.sandbox_bridge_mock import MockBridgeCredential


class AfterCommit:
    """Deliver a one-shot metadata/auth change after actual SQLite commit, before reply."""

    def __init__(
        self,
        connection: sqlite3.Connection,
        target: str,
        callback: Callable[[], None],
        *,
        commit_index: int = 1,
    ) -> None:
        self.real, self.target, self.callback = connection, target, callback
        self.armed, self.fired = target == "lookup", False
        self.commit_index, self.commits = commit_index, 0

    @property
    def in_transaction(self) -> bool:
        return self.real.in_transaction

    def execute(self, sql: str, parameters: tuple[object, ...] = ()) -> sqlite3.Cursor:
        if not self.fired and (
            (self.target == "register" and sql.startswith("INSERT INTO backend_commands"))
            or (self.target == "quiesce" and sql.startswith("UPDATE backend_meta SET epoch"))
            or (
                self.target == "activate"
                and sql.startswith("UPDATE backend_meta SET journal_fence")
            )
            or (
                self.target in {"APPLIED", "ABORTED"}
                and sql.startswith("UPDATE backend_commands")
                and isinstance(parameters[0], str)
                and '"state":"' + self.target + '"' in parameters[0]
            )
        ):
            self.armed = True
        result = self.real.execute(sql, parameters)
        if sql == "COMMIT" and self.armed and not self.fired:
            self.commits += 1
            if self.commits == self.commit_index:
                self.fired = True
                self.callback()
        return result

    def close(self) -> None:
        self.real.close()


@pytest.mark.parametrize("operation", ["lookup", "register", "apply", "close"])
@pytest.mark.parametrize("loss", ["credential", "policy", "fence"])
@pytest.mark.asyncio
async def test_backend_does_not_publish_after_post_commit_authority_loss(
    pair: Pair, operation: str, loss: str
) -> None:
    p = pair
    admission = p.prepare(p.intent())
    ticket = None if operation == "register" else p.register(admission)
    if operation == "lookup":
        assert ticket is not None
        await p.backend.apply(p.credential, p.fence, p.lease, ticket, lambda: None)
    p.journal.close()  # publication authority and read-back must be backend-only
    current = [p.fence]

    def revoke() -> None:
        if loss == "credential":
            p.auth.replace(())
        elif loss == "policy":
            p.policy.replace(BridgePolicyConfig(policy_version="v2"))
        else:
            current[0] = p.backend.quiesce()

    target = {"lookup": "lookup", "register": "register", "apply": "APPLIED", "close": "ABORTED"}[
        operation
    ]
    p.backend._connection = AfterCommit(p.backend._connection, target, revoke)  # type: ignore[assignment]
    with pytest.raises(ForbiddenError):
        if operation == "lookup":
            p.lookup()
        elif operation == "register":
            p.register(admission)
        elif operation == "close":
            p.backend.close_effect(p.credential, p.fence, p.lease, admission)
        else:
            assert ticket is not None
            await p.backend.apply(p.credential, p.fence, p.lease, ticket, lambda: None)
    p.restore_auth()
    p.policy.replace(
        BridgePolicyConfig(
            policy_version="v1",
            grants=(
                BridgeRunGrant(service_id="worker", tenant_id="A", plan_checksum=p.plan.checksum),
            ),
        )
    )
    actual = p.backend.lookup(p.credential, current[0], p.lease, "CREATE")
    expected = (
        "APPLIED"
        if operation in {"lookup", "apply"}
        else ("ABORTED" if operation == "close" or loss == "fence" else "REGISTERED")
    )
    assert actual.state == expected
    assert p.count() == int(operation in {"lookup", "apply"})


def test_quiesce_reply_must_be_current_before_ownership_takeover(pair: Pair) -> None:
    p = pair
    p.register(p.prepare(p.intent()))
    before = p.bridge.session.fence

    def activate_before_reply() -> None:
        p.backend.activate(p.backend._fence(), p.bridge.session)

    p.backend._connection = AfterCommit(p.backend._connection, "quiesce", activate_before_reply)  # type: ignore[assignment]
    with pytest.raises((ForbiddenError, VerificationFailedError)):
        p.compose()
    assert p.journal._connection.execute("SELECT fence FROM journal_meta").fetchone()[0] == before


def test_activate_must_not_publish_a_superseded_active_fence(pair: Pair) -> None:
    p = pair
    sealed = p.backend.quiesce()
    p.backend._connection = AfterCommit(
        p.backend._connection, "activate", lambda: p.backend.quiesce()
    )  # type: ignore[assignment]
    with pytest.raises((ForbiddenError, VerificationFailedError)):
        p.backend.activate(sealed, p.bridge.session)
    assert p.backend._connection.execute("SELECT phase FROM backend_meta").fetchone()[0] == "SEALED"


@pytest.mark.parametrize("corruption", ["command", "events", "outcome"])
@pytest.mark.asyncio
async def test_activation_validates_all_backend_evidence_before_enabling_dispatch(
    pair: Pair, corruption: str
) -> None:
    p = pair
    await p.consumer().consume(p.credential, p.intent())
    sealed = p.backend.quiesce()
    con = p.backend._connection
    if corruption == "command":
        con.execute("UPDATE backend_commands SET checksum=?", ("f" * 64,))
    elif corruption == "events":
        con.execute("DELETE FROM backend_events")
    else:
        con.execute("UPDATE backend_outcomes SET checksum=?", ("f" * 64,))
    with pytest.raises(VerificationFailedError):
        p.backend.activate(sealed, p.bridge.session)
    assert con.execute("SELECT phase FROM backend_meta").fetchone()[0] == "SEALED"


@pytest.mark.parametrize("terminal", ["APPLIED", "ABORTED"])
@pytest.mark.asyncio
async def test_known_terminal_journal_fact_cannot_recreate_missing_backend_authority(
    pair: Pair, terminal: str
) -> None:
    p = pair
    if terminal == "APPLIED":
        await p.consumer().consume(p.credential, p.intent())
    else:
        p.prepare(p.intent())
        p.consumer().recover(p.credential, p.lease, "CREATE")
    # Model missing backend command history while retaining an independently known journal fact.
    with p.backend._transaction() as con:
        con.execute("DELETE FROM backend_outcomes")
        con.execute("DELETE FROM backend_events")
        con.execute("DELETE FROM backend_commands")
    assert p.lookup().state == "UNKNOWN"
    with pytest.raises(VerificationFailedError):
        p.consumer().recover(p.credential, p.lease, "CREATE")
    assert p.lookup().state == "UNKNOWN"
    assert p.backend._connection.execute("SELECT count(*) FROM backend_commands").fetchone()[0] == 0


def second_effect(
    p: Pair, tenant: str
) -> tuple[OwnershipRecord, EffectAdmission, BackendObservation]:
    plan = p.plan.model_copy(
        update={
            "scope": p.plan.scope.model_copy(update={"tenant_id": tenant, "execution_id": "second"})
        }
    )
    credential = SecretStr(token_urlsafe(32))
    identity = BridgeIdentity.model_validate(
        p.identity.model_dump() | {"tenant_id": tenant, "credential_id": "second"}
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
                BridgeRunGrant(service_id="worker", tenant_id="A", plan_checksum=p.plan.checksum),
                BridgeRunGrant(service_id="worker", tenant_id=tenant, plan_checksum=plan.checksum),
            ),
        )
    )
    lease = RuntimeLease(
        runtime_instance_id=uuid4().hex,
        lease_id=uuid4().hex,
        ownership_token=uuid4().hex,
        plan_checksum=plan.checksum,
    )
    intent = p.bridge.prepare_create(credential, plan, lease)
    admission = p.journal.admit_effect(
        p.bridge.session,
        intent,
        "second",
        lambda: p.bridge.check_effect_authority(credential, intent),
    )
    admission = p.journal.begin_effect(
        p.bridge.session, admission, lambda: p.bridge.check_effect_authority(credential, intent)
    )
    proof = p.backend.close_effect(credential, p.fence, lease, admission)
    return intent.record, admission, proof


@pytest.mark.parametrize("tenant", ["A", "B"])
def test_acknowledgement_cannot_use_an_unrelated_current_owner(pair: Pair, tenant: str) -> None:
    p = pair
    owner = p.intent().record
    target_owner, admission, proof = second_effect(p, tenant)
    with pytest.raises(VerificationFailedError):
        p.journal.acknowledge_backend(p.bridge.session, owner, admission, proof)
    assert p.journal.load_effect(p.bridge.session, target_owner, "CREATE").state == "DISPATCHING"


def test_misrouted_journal_read_is_rejected_before_calling_backend_close(pair: Pair) -> None:
    p = pair
    p.prepare(p.intent())
    _, other, _ = second_effect(p, "B")

    def load(session: JournalSession, owner: OwnershipRecord, effect: object) -> EffectAdmission:
        return other

    p.journal.load_effect = load  # type: ignore[method-assign]
    original = p.backend.close_effect
    calls = [0]

    def close(
        credential: SecretStr, fence: BackendFence, lease: RuntimeLease, admission: EffectAdmission
    ) -> BackendObservation:
        calls[0] += 1
        return original(credential, fence, lease, admission)

    p.backend.close_effect = close  # type: ignore[method-assign]
    with pytest.raises(VerificationFailedError):
        p.consumer().recover(p.credential, p.lease, "CREATE")
    assert calls[0] == 0


@pytest.mark.parametrize("field", ["runtime_instance_id", "plan_checksum", "token_digest"])
@pytest.mark.asyncio
async def test_consumer_lookup_binds_complete_lease_identity(pair: Pair, field: str) -> None:
    p = pair
    result = await p.consumer().consume(p.credential, p.intent())
    record = result.backend.record
    assert record is not None and record.receipt is not None
    value = uuid4().hex if field == "runtime_instance_id" else "f" * 64
    binding = record.binding.model_copy(
        update={"ownership": record.binding.ownership.model_copy(update={field: value})}
    )
    receipt = (
        record.receipt
        if field == "token_digest"
        else record.receipt.model_copy(update={field: value})
    )
    forged = BackendObservation.model_validate(
        result.backend.model_dump()
        | {"record": record.model_copy(update={"binding": binding, "receipt": receipt})}
    )

    def lookup(*args: object, **kwargs: object) -> BackendObservation:
        return forged

    p.backend.lookup = lookup  # type: ignore[method-assign]
    with pytest.raises(VerificationFailedError):
        p.consumer().lookup(p.credential, p.lease, "CREATE")


@pytest.mark.asyncio
async def test_lookup_rejects_epoch_changed_during_readback_commit(pair: Pair) -> None:
    p = pair
    await p.consumer().consume(p.credential, p.intent())
    p.journal.close()
    p.backend._connection = AfterCommit(
        p.backend._connection, "lookup", lambda: p.backend.quiesce(), commit_index=2
    )  # type: ignore[assignment]
    with pytest.raises(ForbiddenError):
        p.lookup()
    assert p.count() == 1


def test_quiesce_readback_epoch_change_prevents_ownership_claim(pair: Pair) -> None:
    p = pair
    p.register(p.prepare(p.intent()))
    before = p.bridge.session.fence
    p.backend._connection = AfterCommit(
        p.backend._connection,
        "quiesce",
        lambda: p.backend.activate(p.backend._fence(), p.bridge.session),
        commit_index=2,
    )  # type: ignore[assignment]
    with pytest.raises((ForbiddenError, VerificationFailedError)):
        p.compose()
    assert p.journal._connection.execute("SELECT fence FROM journal_meta").fetchone()[0] == before


@pytest.mark.parametrize("terminal", ["APPLIED", "ABORTED"])
@pytest.mark.asyncio
async def test_terminal_recovery_is_read_only_at_backend_after_takeover(
    pair: Pair, terminal: str
) -> None:
    p = pair
    if terminal == "APPLIED":
        await p.consumer().consume(p.credential, p.intent())
    else:
        p.prepare(p.intent())
        p.consumer().recover(p.credential, p.lease, "CREATE")
    p.reopen()
    before = p.backend._connection.execute("SELECT count(*) FROM backend_events").fetchone()[0]

    def forbidden_close(*args: object, **kwargs: object) -> BackendObservation:
        raise AssertionError("Terminal reconciliation must not close/recreate backend authority")

    p.backend.close_effect = forbidden_close  # type: ignore[method-assign]
    first = p.consumer().recover(p.credential, p.lease, "CREATE")
    assert first.journal.state == terminal and first.backend.fence == p.fence
    assert p.consumer().recover(p.credential, p.lease, "CREATE") == first
    assert (
        p.backend._connection.execute("SELECT count(*) FROM backend_events").fetchone()[0] == before
    )


@pytest.mark.parametrize("state", ["UNKNOWN", "REGISTERED", "IN_FLIGHT", "ABORTED", "APPLIED"])
@pytest.mark.asyncio
async def test_pending_journal_recovery_still_closes_or_acknowledges_actual_backend_fact(
    pair: Pair, state: str
) -> None:
    p = pair
    admission = p.prepare(p.intent())
    if state != "UNKNOWN":
        ticket = p.register(admission)
        if state == "IN_FLIGHT":
            with p.backend._transaction():
                p.backend._move(ticket, "IN_FLIGHT")
        if state == "ABORTED":
            p.backend.close_effect(p.credential, p.fence, p.lease, admission)
        if state == "APPLIED":
            await p.backend.apply(p.credential, p.fence, p.lease, ticket, lambda: None)
    recovered = p.consumer().recover(p.credential, p.lease, "CREATE")
    assert recovered.journal.state == ("APPLIED" if state == "APPLIED" else "ABORTED")
    assert p.count() == int(state == "APPLIED")
    with pytest.raises(VerificationFailedError):
        p.register(admission)


def test_unknown_readback_detects_registration_before_reply_without_inventing_absence(
    pair: Pair,
) -> None:
    p = pair
    admission = p.prepare(p.intent())
    p.backend._connection = AfterCommit(
        p.backend._connection, "lookup", lambda: p.register(admission)
    )  # type: ignore[assignment]
    with pytest.raises(VerificationFailedError):
        p.lookup()
    assert p.lookup().state == "REGISTERED" and p.count() == 0


def test_unknown_lookup_rechecks_credentials_after_readback_commit(pair: Pair) -> None:
    p = pair
    p.prepare(p.intent())
    p.backend._connection = AfterCommit(
        p.backend._connection, "lookup", lambda: p.auth.replace(()), commit_index=2
    )  # type: ignore[assignment]
    with pytest.raises(ForbiddenError):
        p.lookup()
    assert p.backend._connection.execute("SELECT count(*) FROM backend_commands").fetchone()[0] == 0


@pytest.mark.asyncio
async def test_lookup_readback_commit_loss_requires_reopen_and_preserves_applied_fact(
    pair: Pair,
) -> None:
    p = pair
    await p.consumer().consume(p.credential, p.intent())

    def lost() -> None:
        raise sqlite3.OperationalError("private lookup readback ack")

    p.backend._connection = AfterCommit(p.backend._connection, "lookup", lost, commit_index=2)  # type: ignore[assignment]
    with pytest.raises(ProviderUnavailableError) as error:
        p.lookup()
    assert "private" not in str(error.value)
    with pytest.raises(ProviderUnavailableError):
        p.lookup()
    p.reopen_backend()
    assert p.lookup().state == "APPLIED" and p.count() == 1


def test_activation_readback_commit_loss_cannot_start_work_with_an_assumed_fence(
    pair: Pair,
) -> None:
    p = pair
    p.register(p.prepare(p.intent()))

    def lost() -> None:
        raise sqlite3.OperationalError("private activation readback ack")

    p.backend._connection = AfterCommit(p.backend._connection, "activate", lost, commit_index=2)  # type: ignore[assignment]
    with pytest.raises(ProviderUnavailableError):
        p.compose()
    with pytest.raises(ProviderUnavailableError):
        p.lookup()
    p.reopen()
    assert p.consumer().recover(p.credential, p.lease, "CREATE").journal.state == "ABORTED"
    assert p.count() == 0


@pytest.mark.parametrize("backend_state", ["REGISTERED", "IN_FLIGHT"])
@pytest.mark.asyncio
async def test_terminal_applied_journal_does_not_rewrite_a_restored_pending_backend(
    pair: Pair, backend_state: str
) -> None:
    p = pair
    result = await p.consumer().consume(p.credential, p.intent())
    with p.backend._transaction() as con:
        con.execute("DELETE FROM backend_outcomes")
        con.execute("DELETE FROM backend_events")
        con.execute("DELETE FROM backend_commands")
    restored = EffectAdmission.model_validate(
        result.journal.model_dump() | {"state": "DISPATCHING", "revision": 2, "outcome": None}
    )
    ticket = p.register(restored)
    if backend_state == "IN_FLIGHT":
        with p.backend._transaction():
            p.backend._move(ticket, "IN_FLIGHT")
    with pytest.raises(VerificationFailedError):
        p.consumer().recover(p.credential, p.lease, "CREATE")
    assert p.lookup().state == backend_state and p.count() == 0


@pytest.mark.parametrize("terminal", ["APPLIED", "ABORTED"])
@pytest.mark.parametrize("missing", [True, False])
@pytest.mark.asyncio
async def test_direct_backend_close_cannot_recreate_or_overwrite_a_terminal_contradiction(
    pair: Pair, terminal: str, missing: bool
) -> None:
    p = pair
    if terminal == "APPLIED":
        result = await p.consumer().consume(p.credential, p.intent())
    else:
        p.prepare(p.intent())
        result = p.consumer().recover(p.credential, p.lease, "CREATE")
    with p.backend._transaction() as con:
        con.execute("DELETE FROM backend_outcomes")
        con.execute("DELETE FROM backend_events")
        con.execute("DELETE FROM backend_commands")
    if not missing:
        restored = EffectAdmission.model_validate(
            result.journal.model_dump() | {"state": "DISPATCHING", "revision": 2, "outcome": None}
        )
        p.register(restored)
    with pytest.raises(VerificationFailedError):
        p.backend.close_effect(p.credential, p.fence, p.lease, result.journal)
    assert p.lookup().state == ("UNKNOWN" if missing else "REGISTERED")
    assert p.count() == 0
