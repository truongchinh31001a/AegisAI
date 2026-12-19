"""Authenticated intent/reference-journal tests; no bridge dispatch or runtime."""

from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from secrets import token_urlsafe
from uuid import uuid4

import pytest
from pydantic import SecretStr

from aegis.core.errors import ForbiddenError, VerificationFailedError
from aegis.core.sandbox_bridge import (
    BridgeIdentity,
    JournalSession,
    OwnershipObservation,
    OwnershipRecord,
)
from aegis.core.sandbox_launcher import SandboxLaunchPlan
from aegis.core.sandbox_runtime import RuntimeLease
from aegis.sandbox.bridge import AuthenticatedBridgeDesign
from aegis.sandbox.bridge_policy import BridgePolicyConfig, BridgeRunGrant, InMemoryBridgePolicy
from aegis.sandbox.planning import SandboxPlanner
from apps.adapters.sandbox_bridge_mock import (
    MockBridgeAuthenticator,
    MockBridgeCredential,
    MockOwnershipObserver,
)
from apps.adapters.sandbox_ownership_sqlite import SQLiteOwnershipJournal
from apps.sandbox_runtime_smoke import mock_design
from apps.sandbox_smoke import demo_policy, demo_principal, demo_spec


@dataclass
class Rig:
    journal: SQLiteOwnershipJournal
    bridge: AuthenticatedBridgeDesign
    identity: BridgeIdentity
    credential: SecretStr
    auth: MockBridgeAuthenticator
    policy: InMemoryBridgePolicy
    observer: MockOwnershipObserver
    plan: SandboxLaunchPlan
    lease: RuntimeLease
    now: list[datetime]

    def record(self) -> OwnershipRecord:
        return self.journal.load(self.bridge.session, "A", "worker", self.lease.lease_id)


@pytest.fixture
def rig(tmp_path: Path) -> Iterator[Rig]:
    now = [datetime(2026, 12, 1, tzinfo=UTC)]
    plan = SandboxPlanner(mock_design().profile, policy=demo_policy()).plan(
        demo_spec(), (), demo_principal()
    )
    identity = BridgeIdentity(
        service_id="worker",
        tenant_id="A",
        credential_id="cred-v1",
        policy_version="bridge-v1",
        scopes=("launcher:run", "launcher:cleanup"),
        not_before=now[0] - timedelta(seconds=1),
        expires_at=now[0] + timedelta(minutes=5),
    )
    credential = SecretStr(token_urlsafe(32))
    auth = MockBridgeAuthenticator((MockBridgeCredential(secret=credential, identity=identity),))
    policy = InMemoryBridgePolicy(
        BridgePolicyConfig(
            policy_version="bridge-v1",
            grants=(
                BridgeRunGrant(service_id="worker", tenant_id="A", plan_checksum=plan.checksum),
            ),
        )
    )
    observer = MockOwnershipObserver()
    journal = SQLiteOwnershipJournal(tmp_path / "ownership.sqlite3", create=True)
    bridge = AuthenticatedBridgeDesign(
        journal=journal, authenticator=auth, policy=policy, observer=observer, clock=lambda: now[0]
    )
    lease = RuntimeLease(
        runtime_instance_id=uuid4().hex,
        lease_id=uuid4().hex,
        ownership_token=uuid4().hex,
        plan_checksum=plan.checksum,
    )
    try:
        yield Rig(journal, bridge, identity, credential, auth, policy, observer, plan, lease, now)
    finally:
        journal.close()


def test_happy_metadata_lifecycle_commits_before_returning_disabled_intent(rig: Rig) -> None:
    create = rig.bridge.prepare_create(rig.credential, rig.plan, rig.lease)
    assert create.record == rig.record() and create.record.state == "CREATE_PENDING"
    assert create.execution == "disabled" and not hasattr(rig.bridge, "dispatch")
    rig.observer.state, rig.observer.resource_id = "CREATED", uuid4().hex
    rig.observer.creation_settled = True
    created = rig.bridge.confirm(rig.credential, rig.lease, revision=create.record.revision)
    assert created.state == "CREATED" and created.resource_id is not None
    start = rig.bridge.prepare_start(rig.credential, rig.lease, revision=created.revision)
    assert start.record == rig.record() and start.record.state == "START_PENDING"
    rig.observer.state = "RUNNING"
    running = rig.bridge.confirm(rig.credential, rig.lease, revision=start.record.revision)
    assert running.state == "RUNNING"
    rig.observer.state, rig.observer.resource_id = "ABSENT", None
    rig.observer.creation_settled = rig.observer.no_descendants = True
    cleaned = rig.bridge.reconcile(rig.credential, rig.lease)
    assert cleaned.state == "CLEANED" and cleaned.cleanup_verified and cleaned.commands_sealed
    events = rig.journal.events(rig.bridge.session, "A", "worker")
    assert [e.state for e in events] == [
        "CREATE_PENDING",
        "CREATED",
        "START_PENDING",
        "RUNNING",
        "SEALED",
        "CLEANED",
    ]
    assert [e.revision for e in events] == list(range(1, 7))
    assert rig.bridge.reconcile(rig.credential, rig.lease) == cleaned
    assert rig.journal.events(rig.bridge.session, "A", "worker") == events


@pytest.mark.parametrize(
    "kind",
    ["unknown", "expired", "future", "scope", "tenant", "service", "version", "forged-identity"],
)
def test_auth_and_approval_denial_has_no_ownership_event_or_observation(
    rig: Rig, kind: str
) -> None:
    credential = rig.credential
    identity = rig.identity
    changes = {
        "expired": {"expires_at": rig.now[0]},
        "future": {"not_before": rig.now[0] + timedelta(seconds=1)},
        "scope": {"scopes": ()},
        "tenant": {"tenant_id": "B"},
        "service": {"service_id": "other"},
        "version": {"policy_version": "stale"},
    }.get(kind, {})
    if changes:
        rig.auth.replace(
            (MockBridgeCredential(secret=credential, identity=identity.model_copy(update=changes)),)
        )
    if kind == "unknown":
        credential = SecretStr(token_urlsafe(32))
    elif kind == "forged-identity":
        credential = identity  # type: ignore[assignment]
    with pytest.raises(ForbiddenError):
        rig.bridge.prepare_create(credential, rig.plan, rig.lease)
    assert rig.journal.events(rig.bridge.session, "A", "worker") == () and rig.observer.calls == 0


@pytest.mark.parametrize("field", ["ownership_token", "runtime_instance_id", "plan_checksum"])
def test_raw_lease_is_not_sufficient_for_foreign_cleanup(rig: Rig, field: str) -> None:
    rig.bridge.prepare_create(rig.credential, rig.plan, rig.lease)
    wrong = rig.lease.model_copy(update={field: "f" * (64 if field == "plan_checksum" else 32)})
    with pytest.raises(ForbiddenError):
        rig.bridge.reconcile(rig.credential, wrong)
    assert rig.record().state == "CREATE_PENDING" and rig.observer.calls == 0


def test_run_revocation_does_not_grant_start_but_valid_owner_cleanup_remains_possible(
    rig: Rig,
) -> None:
    rig.bridge.prepare_create(rig.credential, rig.plan, rig.lease)
    rig.observer.state, rig.observer.resource_id = "CREATED", uuid4().hex
    rig.observer.creation_settled = True
    created = rig.bridge.confirm(rig.credential, rig.lease, revision=1)
    rig.policy.replace(BridgePolicyConfig(policy_version="bridge-v1"))
    with pytest.raises(ForbiddenError):
        rig.bridge.prepare_start(rig.credential, rig.lease, revision=created.revision)
    rig.observer.state, rig.observer.resource_id = "ABSENT", None
    rig.observer.creation_settled = rig.observer.no_descendants = True
    assert rig.bridge.reconcile(rig.credential, rig.lease).state == "CLEANED"


def test_cleanup_requires_current_separate_scope_and_allows_credential_rotation(rig: Rig) -> None:
    rig.bridge.prepare_create(rig.credential, rig.plan, rig.lease)
    rig.auth.replace(
        (
            MockBridgeCredential(
                secret=rig.credential,
                identity=rig.identity.model_copy(update={"scopes": ("launcher:run",)}),
            ),
        )
    )
    with pytest.raises(ForbiddenError):
        rig.bridge.reconcile(rig.credential, rig.lease)
    assert rig.observer.calls == 0
    replacement = SecretStr(token_urlsafe(32))
    rig.auth.replace(
        (
            MockBridgeCredential(
                secret=replacement,
                identity=rig.identity.model_copy(
                    update={"credential_id": "cred-v2", "scopes": ("launcher:cleanup",)}
                ),
            ),
        )
    )
    rig.observer.state = "ABSENT"
    rig.observer.creation_settled = rig.observer.no_descendants = True
    assert rig.bridge.reconcile(replacement, rig.lease).state == "CLEANED"


@pytest.mark.parametrize(
    "kind",
    [
        "default-unknown",
        "absent-unsettled",
        "absent-descendants",
        "running",
        "wrong-session",
        "wrong-lease",
        "wrong-generation",
        "wrong-plan",
        "wrong-revision",
        "exception",
    ],
)
def test_missing_or_foreign_observer_proof_quarantines_instead_of_claiming_clean(
    rig: Rig, kind: str
) -> None:
    rig.bridge.prepare_create(rig.credential, rig.plan, rig.lease)
    if kind != "default-unknown":
        rig.observer.state = "ABSENT"
        rig.observer.creation_settled = kind != "absent-unsettled"
        rig.observer.no_descendants = kind != "absent-descendants"
    if kind == "running":
        rig.observer.state, rig.observer.resource_id, rig.observer.no_descendants = (
            "RUNNING",
            uuid4().hex,
            False,
        )
    original = rig.observer.observe

    def bad(session: JournalSession, record: OwnershipRecord) -> OwnershipObservation:
        if kind == "exception":
            raise RuntimeError("private-canary")
        value = original(session, record)
        updates = {
            "wrong-session": {"session": session.model_copy(update={"fence": session.fence + 1})},
            "wrong-lease": {"lease_id": "f" * 32},
            "wrong-generation": {"runtime_instance_id": "f" * 32},
            "wrong-plan": {"plan_checksum": "f" * 64},
            "wrong-revision": {"revision": record.revision + 1},
        }.get(kind, {})
        return value.model_copy(update=updates)

    rig.observer.observe = bad  # type: ignore[method-assign]
    result = rig.bridge.reconcile(rig.credential, rig.lease)
    assert result.state == "QUARANTINED" and result.commands_sealed and not result.cleanup_verified
    assert "private-canary" not in result.model_dump_json()


@pytest.mark.parametrize("kind", ["auth-revoked", "expired", "policy-revoked"])
def test_authority_change_during_observation_cannot_publish_confirmation(
    rig: Rig, kind: str
) -> None:
    rig.bridge.prepare_create(rig.credential, rig.plan, rig.lease)
    rig.observer.state, rig.observer.resource_id = "CREATED", uuid4().hex

    def change() -> None:
        if kind == "auth-revoked":
            rig.auth.replace(())
        elif kind == "expired":
            rig.now[0] += timedelta(hours=1)
        else:
            rig.policy.replace(BridgePolicyConfig(policy_version="bridge-v1"))

    rig.observer.before_observe = change
    with pytest.raises(ForbiddenError):
        rig.bridge.confirm(rig.credential, rig.lease, revision=1)
    assert rig.record().state == "CREATE_PENDING" and rig.record().revision == 1


def test_new_fencing_session_prevents_old_writer_and_quarantines_pending_intents(rig: Rig) -> None:
    rig.bridge.prepare_create(rig.credential, rig.plan, rig.lease)
    newer = AuthenticatedBridgeDesign(
        journal=rig.journal,
        authenticator=rig.auth,
        policy=rig.policy,
        observer=rig.observer,
        clock=lambda: rig.now[0],
    )
    assert newer.session.fence == rig.bridge.session.fence + 1
    with pytest.raises(ForbiddenError):
        rig.bridge.confirm(rig.credential, rig.lease, revision=1)
    record = rig.journal.load(newer.session, "A", "worker", rig.lease.lease_id)
    assert record.state == "QUARANTINED" and record.commands_sealed
    with pytest.raises(VerificationFailedError):
        newer.prepare_start(rig.credential, rig.lease, revision=record.revision)


@pytest.mark.parametrize("revision", [0, 2, True])
def test_stale_or_invalid_revision_never_emits_start_intent(rig: Rig, revision: int) -> None:
    rig.bridge.prepare_create(rig.credential, rig.plan, rig.lease)
    with pytest.raises(VerificationFailedError):
        rig.bridge.prepare_start(rig.credential, rig.lease, revision=revision)
    assert rig.record().state == "CREATE_PENDING"


def test_duplicate_execution_under_new_lease_is_never_replayed(rig: Rig) -> None:
    first = rig.bridge.prepare_create(rig.credential, rig.plan, rig.lease)
    with pytest.raises(VerificationFailedError):
        rig.bridge.prepare_create(
            rig.credential, rig.plan, rig.lease.model_copy(update={"lease_id": uuid4().hex})
        )
    assert rig.record() == first.record
    assert len(rig.journal.events(rig.bridge.session, "A", "worker")) == 1


def test_policy_revoked_during_fresh_auth_check_cannot_commit_create_intent(rig: Rig) -> None:
    original = rig.auth.authenticate
    calls = 0

    def authenticate(credential: SecretStr) -> BridgeIdentity:
        nonlocal calls
        calls += 1
        identity = original(credential)
        if calls == 2:
            rig.policy.replace(BridgePolicyConfig(policy_version="bridge-v1"))
        return identity

    rig.auth.authenticate = authenticate  # type: ignore[method-assign]
    with pytest.raises(ForbiddenError):
        rig.bridge.prepare_create(rig.credential, rig.plan, rig.lease)
    assert rig.journal.events(rig.bridge.session, "A", "worker") == ()


def test_late_observation_after_fencing_takeover_cannot_confirm_a_resource(rig: Rig) -> None:
    rig.bridge.prepare_create(rig.credential, rig.plan, rig.lease)
    rig.observer.state, rig.observer.resource_id = "CREATED", uuid4().hex
    sessions: list[JournalSession] = []
    rig.observer.before_observe = lambda: sessions.append(rig.journal.claim())
    with pytest.raises(ForbiddenError):
        rig.bridge.confirm(rig.credential, rig.lease, revision=1)
    recovered = rig.journal.load(sessions[0], "A", "worker", rig.lease.lease_id)
    assert recovered.state == "QUARANTINED" and recovered.resource_id is None


def test_revoked_cleanup_credential_leaves_seal_instead_of_publishing_clean(rig: Rig) -> None:
    rig.bridge.prepare_create(rig.credential, rig.plan, rig.lease)
    rig.observer.state = "ABSENT"
    rig.observer.creation_settled = rig.observer.no_descendants = True
    rig.observer.before_observe = lambda: rig.auth.replace(())
    with pytest.raises(ForbiddenError):
        rig.bridge.reconcile(rig.credential, rig.lease)
    assert rig.record().state == "SEALED" and not rig.record().cleanup_verified


def test_journal_never_persists_credentials_raw_ownership_token_or_submitted_code(rig: Rig) -> None:
    rig.bridge.prepare_create(rig.credential, rig.plan, rig.lease)
    db = Path(rig.journal._connection.execute("PRAGMA database_list").fetchone()[2])
    raw = db.read_bytes()
    assert rig.credential.get_secret_value().encode() not in raw
    assert rig.lease.ownership_token.encode() not in raw
    assert demo_spec().code.encode() not in raw
    assert rig.record().token_digest.encode() in raw


def test_unsettled_creation_observation_cannot_authorize_a_start_intent(rig: Rig) -> None:
    rig.bridge.prepare_create(rig.credential, rig.plan, rig.lease)
    rig.observer.state, rig.observer.resource_id = "CREATED", uuid4().hex
    assert not rig.observer.creation_settled
    record = rig.bridge.confirm(rig.credential, rig.lease, revision=1)
    assert record.state == "QUARANTINED"
    with pytest.raises(VerificationFailedError):
        rig.bridge.prepare_start(rig.credential, rig.lease, revision=record.revision)
