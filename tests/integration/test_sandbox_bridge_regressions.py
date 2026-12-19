"""P4-06 baseline-reproducing bridge/metadata failure windows, never runtime effects."""

import asyncio
import json
import sqlite3
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from secrets import token_urlsafe
from uuid import uuid4

import httpx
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
from aegis.core.sandbox_bridge import BridgeIdentity, BridgeReceipt, JournalSession, OwnershipRecord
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
from apps.adapters.sandbox_bridge_wire import (
    BRIDGE_PROTOCOL,
    BridgeWireLimits,
    MockBridgeWireClient,
    MockBridgeWireServer,
)
from apps.adapters.sandbox_ownership_sqlite import SQLiteOwnershipJournal
from apps.sandbox_runtime_smoke import mock_design
from apps.sandbox_smoke import demo_policy, demo_principal, demo_spec


@dataclass
class Context:
    journal: SQLiteOwnershipJournal
    bridge: AuthenticatedBridgeDesign
    auth: MockBridgeAuthenticator
    policy: InMemoryBridgePolicy
    observer: MockOwnershipObserver
    credential: SecretStr
    plan: SandboxLaunchPlan
    lease: RuntimeLease
    identity: BridgeIdentity
    now: datetime


@pytest.fixture
def context(tmp_path: Path) -> Iterator[Context]:
    now = datetime(2026, 12, 1, tzinfo=UTC)
    p = SandboxPlanner(mock_design().profile, policy=demo_policy()).plan(
        demo_spec(), (), demo_principal()
    )
    identity = BridgeIdentity(
        service_id="worker",
        tenant_id="A",
        credential_id="test",
        policy_version="v1",
        scopes=("launcher:run", "launcher:cleanup"),
        not_before=now - timedelta(seconds=1),
        expires_at=now + timedelta(minutes=5),
    )
    credential = SecretStr(token_urlsafe(32))
    auth = MockBridgeAuthenticator((MockBridgeCredential(secret=credential, identity=identity),))
    policy = InMemoryBridgePolicy(
        BridgePolicyConfig(
            policy_version="v1",
            grants=(BridgeRunGrant(service_id="worker", tenant_id="A", plan_checksum=p.checksum),),
        )
    )
    observer = MockOwnershipObserver()
    journal = SQLiteOwnershipJournal(tmp_path / "review.sqlite3", create=True)
    bridge = AuthenticatedBridgeDesign(
        journal=journal, authenticator=auth, policy=policy, observer=observer, clock=lambda: now
    )
    lease = RuntimeLease(
        runtime_instance_id=uuid4().hex,
        lease_id=uuid4().hex,
        ownership_token=uuid4().hex,
        plan_checksum=p.checksum,
    )
    try:
        yield Context(journal, bridge, auth, policy, observer, credential, p, lease, identity, now)
    finally:
        journal.close()


@pytest.mark.parametrize("kind", ["credential", "policy", "fence"])
def test_post_commit_authority_loss_cannot_publish_a_create_intent(
    context: Context, kind: str
) -> None:
    c = context
    original = c.journal.reserve

    def reserve(session: JournalSession, record: OwnershipRecord, actor: str) -> OwnershipRecord:
        result = original(session, record, actor)
        if kind == "credential":
            c.auth.replace(())
        elif kind == "policy":
            c.policy.replace(BridgePolicyConfig(policy_version="v1"))
        else:
            c.journal.claim()
        return result

    c.journal.reserve = reserve  # type: ignore[method-assign]
    with pytest.raises(ForbiddenError):
        c.bridge.prepare_create(c.credential, c.plan, c.lease)
    assert c.journal._connection.execute("SELECT count(*) FROM ownership").fetchone()[0] == 1


@pytest.mark.parametrize("field", ["tenant_id", "profile_checksum"])
def test_inexact_journal_receipt_is_not_an_effect_intent(context: Context, field: str) -> None:
    c = context
    original = c.journal.reserve

    def reserve(session: JournalSession, record: OwnershipRecord, actor: str) -> OwnershipRecord:
        result = original(session, record, actor)
        return result.model_copy(update={field: "B" if field == "tenant_id" else "f" * 64})

    c.journal.reserve = reserve  # type: ignore[method-assign]
    with pytest.raises(VerificationFailedError):
        c.bridge.prepare_create(c.credential, c.plan, c.lease)


def test_start_receipt_cannot_retarget_a_registered_resource(context: Context) -> None:
    c = context
    c.bridge.prepare_create(c.credential, c.plan, c.lease)
    c.observer.state, c.observer.resource_id, c.observer.creation_settled = (
        "CREATED",
        uuid4().hex,
        True,
    )
    created = c.bridge.confirm(c.credential, c.lease, revision=1)
    original = c.journal.replace

    def replace(
        session: JournalSession, expected_revision: int, record: OwnershipRecord, actor: str
    ) -> OwnershipRecord:
        result = original(session, expected_revision, record, actor)
        return result.model_copy(update={"resource_id": "f" * 32})

    c.journal.replace = replace  # type: ignore[method-assign]
    with pytest.raises(VerificationFailedError):
        c.bridge.prepare_start(c.credential, c.lease, revision=created.revision)


@pytest.mark.parametrize("kind", ["hidden-pending", "corrupt-terminal"])
def test_takeover_checks_terminal_rows_instead_of_trusting_the_state_index(
    context: Context, kind: str
) -> None:
    c = context
    c.bridge.prepare_create(c.credential, c.plan, c.lease)
    if kind == "hidden-pending":
        c.journal._connection.execute("UPDATE ownership SET state='CLEANED'")
    else:
        c.observer.state = "ABSENT"
        c.observer.creation_settled = c.observer.no_descendants = True
        c.bridge.reconcile(c.credential, c.lease)
        c.journal._connection.execute("UPDATE ownership SET checksum=?", ("f" * 64,))
    with pytest.raises(VerificationFailedError):
        c.journal.claim()


@pytest.mark.parametrize("kind", ["missing", "wrong-lease"])
def test_record_without_its_atomic_event_history_cannot_be_used(
    context: Context, kind: str
) -> None:
    c = context
    c.bridge.prepare_create(c.credential, c.plan, c.lease)
    if kind == "missing":
        c.journal._connection.execute("DELETE FROM events")
    else:
        row = c.journal._connection.execute("SELECT body FROM events").fetchone()[0]
        c.journal._connection.execute(
            "UPDATE events SET body=?", (row.replace(c.lease.lease_id, "f" * 32),)
        )
    with pytest.raises(VerificationFailedError):
        c.journal.load(c.bridge.session, "A", "worker", c.lease.lease_id)


class FaultConnection:
    def __init__(self, connection: sqlite3.Connection, *, commit: bool) -> None:
        self.real = connection
        self.commit = commit
        self.fired = False

    @property
    def in_transaction(self) -> bool:
        return self.real.in_transaction

    def execute(self, sql: str, parameters: tuple[object, ...] = ()) -> sqlite3.Cursor:
        if not self.fired and sql == ("COMMIT" if self.commit else "ROLLBACK"):
            self.fired = True
            if self.commit:
                self.real.execute(sql)
            raise sqlite3.OperationalError("private storage fault")
        return self.real.execute(sql, parameters)

    def close(self) -> None:
        self.real.close()


class FullConnection(FaultConnection):
    def execute(self, sql: str, parameters: tuple[object, ...] = ()) -> sqlite3.Cursor:
        if sql.startswith("INSERT INTO events"):
            error = sqlite3.OperationalError("private disk full")
            error.sqlite_errorcode = sqlite3.SQLITE_FULL
            raise error
        return self.real.execute(sql, parameters)


@pytest.mark.parametrize("kind", ["commit-ack", "rollback"])
def test_uncertain_transaction_retires_connection_until_explicit_reopen(
    context: Context, kind: str
) -> None:
    c = context
    c.journal._connection = FaultConnection(c.journal._connection, commit=kind == "commit-ack")  # type: ignore[assignment]
    if kind == "rollback":
        c.journal._connection.execute(
            "CREATE TRIGGER fail_event BEFORE INSERT ON events "
            "BEGIN SELECT RAISE(FAIL,'private'); END"
        )
    with pytest.raises((ProviderUnavailableError, VerificationFailedError)):
        c.bridge.prepare_create(c.credential, c.plan, c.lease)
    for _ in range(2):
        with pytest.raises(ProviderUnavailableError):
            c.journal.claim()


@pytest.mark.parametrize("kind", ["orphaned-events", "changed-store"])
def test_incoherent_store_cannot_bootstrap_new_recovery_authority(
    context: Context, kind: str
) -> None:
    c = context
    c.bridge.prepare_create(c.credential, c.plan, c.lease)
    if kind == "orphaned-events":
        c.journal._connection.execute("PRAGMA foreign_keys=OFF")
        c.journal._connection.execute("DELETE FROM ownership")
        c.journal._connection.execute("PRAGMA foreign_keys=ON")
    else:
        c.journal._connection.execute("UPDATE journal_meta SET store_id=?", (uuid4().hex,))
    with pytest.raises(VerificationFailedError):
        c.journal.claim()


def test_consumer_boundary_review_is_repeatable_and_never_consumes_or_dispatches(
    context: Context,
) -> None:
    c = context
    intent = c.bridge.prepare_create(c.credential, c.plan, c.lease)
    events = c.journal.events(c.bridge.session, "A", "worker")
    for _ in range(2):
        review = c.bridge.review_intent(c.credential, intent)
        assert review.decision == "VALIDATED_NO_DISPATCH"
        assert review.receipt.dispatch == "disabled"
        assert review.receipt.state == "CREATE_PENDING"
    assert c.journal.events(c.bridge.session, "A", "worker") == events
    assert c.observer.calls == 0


@pytest.mark.parametrize("loss", ["credential", "policy", "seal", "fence", "fabrication"])
def test_saved_intent_cannot_restore_authority(context: Context, loss: str) -> None:
    c = context
    intent = c.bridge.prepare_create(c.credential, c.plan, c.lease)
    if loss == "credential":
        c.auth.replace(())
    elif loss == "policy":
        c.policy.replace(BridgePolicyConfig(policy_version="v1"))
    elif loss == "seal":
        c.bridge.reconcile(c.credential, c.lease)
    elif loss == "fence":
        c.journal.claim()
    else:
        intent = intent.model_copy(
            update={"record": intent.record.model_copy(update={"profile_checksum": "f" * 64})}
        )
    with pytest.raises((ForbiddenError, VerificationFailedError)):
        c.bridge.review_intent(c.credential, intent)


def rotate(c: Context, **changes: object) -> SecretStr:
    credential = SecretStr(token_urlsafe(32))
    identity = BridgeIdentity.model_validate(c.identity.model_dump() | changes)
    c.auth.replace((MockBridgeCredential(secret=credential, identity=identity),))
    return credential


def test_rotated_owner_can_inspect_after_token_loss_but_cannot_recover_mutation_token(
    context: Context,
) -> None:
    c = context
    c.bridge.prepare_create(c.credential, c.plan, c.lease)
    replacement = rotate(c, credential_id="rotated", scopes=("launcher:cleanup",))
    before = c.journal.events(c.bridge.session, "A", "worker")
    receipt = c.bridge.recovery_status(replacement, c.lease.lease_id)
    assert receipt.credential_recovery == "not-provided"
    assert "ownership_token" not in receipt.model_dump()
    assert "token_digest" not in receipt.model_dump()
    assert c.journal.events(c.bridge.session, "A", "worker") == before
    with pytest.raises(ForbiddenError):
        c.bridge.reconcile(replacement, c.lease.model_copy(update={"ownership_token": uuid4().hex}))
    with pytest.raises(ForbiddenError):
        c.bridge.prepare_start(replacement, c.lease, revision=1)
    with pytest.raises(ForbiddenError):
        c.bridge.recovery_status(c.credential, c.lease.lease_id)


@pytest.mark.parametrize(
    "change",
    [
        {"tenant_id": "foreign"},
        {"service_id": "foreign"},
        {"scopes": ("launcher:run",)},
        {"expires_at": datetime(2026, 12, 1, tzinfo=UTC)},
        {"policy_version": "obsolete"},
    ],
)
def test_status_requires_current_owner_cleanup_authority(
    context: Context, change: dict[str, object]
) -> None:
    c = context
    c.bridge.prepare_create(c.credential, c.plan, c.lease)
    replacement = rotate(c, **change)
    with pytest.raises(ForbiddenError):
        c.bridge.recovery_status(replacement, c.lease.lease_id)


def test_lost_service_credential_denies_before_storage(context: Context) -> None:
    c = context
    c.auth.replace(())
    c.journal.close()
    with pytest.raises(ForbiddenError):
        c.bridge.recovery_status(c.credential, c.lease.lease_id)


def create_payload(c: Context) -> dict[str, object]:
    return {"plan": c.plan.model_dump(mode="json"), "lease": c.lease.model_dump(mode="json")}


def wire_request(
    c: Context, *, operation: str = "prepare_create", payload: dict[str, object] | None = None
) -> dict[str, object]:
    return {
        "protocol": BRIDGE_PROTOCOL,
        "request_id": uuid4().hex,
        "operation": operation,
        "payload": create_payload(c) if payload is None else payload,
    }


@pytest.mark.asyncio
async def test_mock_wire_lifecycle_only_returns_redacted_receipts(context: Context) -> None:
    c = context
    server = MockBridgeWireServer(c.bridge)
    responses: list[httpx.Response] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        response = await server.handle_request(request)
        responses.append(response)
        return response

    async with MockBridgeWireClient(httpx.MockTransport(handler)) as client:
        first = await client.request("prepare_create", create_payload(c), c.credential)
        assert first.state == "CREATE_PENDING"
        assert (
            await client.request("status", {"lease_id": c.lease.lease_id}, c.credential)
        ) == first
        c.observer.state, c.observer.resource_id, c.observer.creation_settled = (
            "CREATED",
            uuid4().hex,
            True,
        )
        created = await client.request(
            "confirm", {"lease": c.lease.model_dump(mode="json"), "revision": 1}, c.credential
        )
        started = await client.request(
            "prepare_start",
            {"lease": c.lease.model_dump(mode="json"), "revision": created.revision},
            c.credential,
        )
        assert started.state == "START_PENDING"
        c.observer.state = "RUNNING"
        running = await client.request(
            "confirm",
            {"lease": c.lease.model_dump(mode="json"), "revision": started.revision},
            c.credential,
        )
        assert running.state == "RUNNING"
        c.observer.state, c.observer.resource_id = "ABSENT", None
        c.observer.no_descendants = True
        clean = await client.request(
            "reconcile", {"lease": c.lease.model_dump(mode="json")}, c.credential
        )
        assert clean.cleanup_verified and clean.commands_sealed
    for response in responses:
        assert response.is_closed
        assert c.credential.get_secret_value() not in response.text
        assert c.lease.ownership_token not in response.text
        assert "token_digest" not in response.text
        assert "resource_id" not in response.text
        assert response.json()["result"]["dispatch"] == "disabled"


@pytest.mark.parametrize(
    "operation", ["dispatch", "consume", "review_intent", "claim", "adopt", "rotate_credential"]
)
@pytest.mark.asyncio
async def test_wire_cannot_access_effect_or_bootstrap_operations(
    context: Context, operation: str
) -> None:
    c = context
    response = await MockBridgeWireServer(c.bridge).handle_request(
        httpx.Request(
            "POST",
            "http://bridge.invalid/v1/bridge/" + operation,
            json=wire_request(c, operation=operation),
            headers={"Authorization": "Bearer " + c.credential.get_secret_value()},
        )
    )
    assert response.status_code == 400
    assert c.journal._connection.execute("SELECT count(*) FROM ownership").fetchone()[0] == 0


@pytest.mark.parametrize(
    "field", ["identity", "session", "observation", "cleanup_verified", "docker_options"]
)
@pytest.mark.asyncio
async def test_wire_rejects_client_authority_and_effect_fields(
    context: Context, field: str
) -> None:
    c = context
    payload = create_payload(c) | {field: {"privileged": True}}
    async with MockBridgeWireClient(
        httpx.MockTransport(MockBridgeWireServer(c.bridge).handle_request)
    ) as client:
        with pytest.raises(InvalidInputError):
            await client.request("prepare_create", payload, c.credential)
    assert c.observer.calls == 0
    assert c.journal._connection.execute("SELECT count(*) FROM ownership").fetchone()[0] == 0


@pytest.mark.parametrize(
    "headers",
    [
        [],
        [("Authorization", "Bearer short")],
        [("Authorization", "Bearer " + "a" * 40), ("Authorization", "Bearer " + "b" * 40)],
    ],
)
@pytest.mark.asyncio
async def test_missing_or_ambiguous_wire_credential_fails_closed(
    context: Context, headers: list[tuple[str, str]]
) -> None:
    response = await MockBridgeWireServer(context.bridge).handle_request(
        httpx.Request(
            "POST",
            "http://bridge.invalid/v1/bridge/prepare_create",
            json=wire_request(context),
            headers=headers,
        )
    )
    assert response.status_code == 403
    assert response.json()["error"] == ForbiddenError().to_dict()


@pytest.mark.parametrize(
    "fault",
    [
        "protocol",
        "request_id",
        "operation",
        "result_extra",
        "state",
        "lease",
        "encoding",
        "duplicate",
        "too_large",
        "error_bool",
        "private_error",
    ],
)
@pytest.mark.asyncio
async def test_client_rejects_malformed_or_uncorrelated_response(
    context: Context, fault: str
) -> None:
    c = context
    receipt = c.bridge.recovery_status(
        c.credential, c.bridge.prepare_create(c.credential, c.plan, c.lease).lease.lease_id
    )
    replies: list[httpx.Response] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        value = json.loads(request.content)
        result = receipt.model_dump(mode="json")
        envelope = {k: value[k] for k in ("protocol", "request_id", "operation")} | {
            "result": result
        }
        status = 200
        headers = {"Content-Type": "application/json"}
        if fault in {"protocol", "request_id", "operation"}:
            envelope[fault] = "wrong"
        elif fault == "result_extra":
            result["ownership_token"] = c.lease.ownership_token
        elif fault == "state":
            result["state"] = "RUNNING"
        elif fault == "lease":
            result["lease_id"] = uuid4().hex
        elif fault == "encoding":
            headers["Content-Encoding"] = "br"
        elif fault in {"error_bool", "private_error"}:
            envelope.pop("result")
            error = ForbiddenError().to_dict()
            error["retryable" if fault == "error_bool" else "message"] = (
                0 if fault == "error_bool" else "private"
            )
            envelope["error"] = error
            status = 403
        raw = json.dumps(envelope).encode()
        if fault == "duplicate":
            raw = raw[:-1] + b',"protocol":"duplicate"}'
        if fault == "too_large":
            raw = b" " * 32_769
        response = httpx.Response(status, content=raw, headers=headers)
        replies.append(response)
        return response

    async with MockBridgeWireClient(httpx.MockTransport(handler)) as client:
        with pytest.raises((VerificationFailedError, ProviderUnavailableError)):
            await client.request("prepare_create", create_payload(c), c.credential)
    assert len(replies) == 1
    assert replies[0].is_closed


@pytest.mark.asyncio
async def test_lost_reply_has_no_retry_and_status_does_not_replay_effect(context: Context) -> None:
    c = context
    server = MockBridgeWireServer(c.bridge)
    calls = 0

    async def lose_reply(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        await server.handle_request(request)
        raise httpx.ReadError("private lost reply")

    async with MockBridgeWireClient(httpx.MockTransport(lose_reply)) as client:
        with pytest.raises(ProviderUnavailableError) as error:
            await client.request("prepare_create", create_payload(c), c.credential)
        assert "private" not in str(error.value)
    assert calls == 1
    async with MockBridgeWireClient(httpx.MockTransport(server.handle_request)) as client:
        receipt = await client.request("status", {"lease_id": c.lease.lease_id}, c.credential)
        assert receipt.state == "CREATE_PENDING" and receipt.revision == 1
        with pytest.raises(VerificationFailedError):
            await client.request("prepare_create", create_payload(c), c.credential)
    assert len(c.journal.events(c.bridge.session, "A", "worker")) == 1
    assert c.observer.calls == 0


@pytest.mark.asyncio
async def test_client_timeout_cancellation_and_credential_are_per_call(context: Context) -> None:
    c = context
    entered = asyncio.Event()
    calls = 0

    async def stalled(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        entered.set()
        await asyncio.Event().wait()
        raise AssertionError("unreachable")

    async with MockBridgeWireClient(
        httpx.MockTransport(stalled), limits=BridgeWireLimits(operation_timeout_seconds=0.02)
    ) as client:
        with pytest.raises(OperationTimeoutError):
            await client.request("prepare_create", create_payload(c), c.credential)
        entered.clear()
        task = asyncio.create_task(
            client.request("prepare_create", create_payload(c), c.credential)
        )
        await entered.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    assert calls == 2
    server = MockBridgeWireServer(c.bridge)
    async with MockBridgeWireClient(httpx.MockTransport(server.handle_request)) as client:
        await client.request("prepare_create", create_payload(c), c.credential)
        c.auth.replace(())
        with pytest.raises(ForbiddenError):
            await client.request("status", {"lease_id": c.lease.lease_id}, c.credential)


def test_real_transport_and_falsy_configuration_cannot_enable_defaults(context: Context) -> None:
    transport = httpx.AsyncHTTPTransport()
    with pytest.raises(InvalidInputError):
        MockBridgeWireClient(transport)  # type: ignore[arg-type]
    with pytest.raises(InvalidInputError):
        MockBridgeWireServer(context.bridge, limits=False)  # type: ignore[arg-type]
    with pytest.raises(InvalidInputError):
        MockBridgeWireClient(httpx.MockTransport(lambda _: httpx.Response(500)), limits=False)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    "fault", ["query", "content-type", "encoding", "version", "route", "oversized", "deep-json"]
)
@pytest.mark.asyncio
async def test_server_rejects_bad_wire_before_metadata_mutation(
    context: Context, fault: str
) -> None:
    c = context
    body = wire_request(c)
    url = "http://bridge.invalid/v1/bridge/prepare_create"
    headers = {
        "Content-Type": "application/json",
        "Authorization": "Bearer " + c.credential.get_secret_value(),
    }
    if fault == "query":
        url += "?unsafe=1"
    elif fault == "content-type":
        headers["Content-Type"] = "text/plain"
    elif fault == "encoding":
        headers["Content-Encoding"] = "gzip"
    elif fault == "version":
        body["protocol"] = "aegis-bridge-v0"
    elif fault == "route":
        url = "http://bridge.invalid/v1/bridge/status"
    raw = json.dumps(body).encode()
    if fault == "oversized":
        raw = b" " * 1_048_577
    if fault == "deep-json":
        raw = b"[" * 2000 + b"]" * 2000
    response = await MockBridgeWireServer(c.bridge).handle_request(
        httpx.Request("POST", url, content=raw, headers=headers)
    )
    assert response.status_code == 400
    assert c.journal._connection.execute("SELECT count(*) FROM ownership").fetchone()[0] == 0


@pytest.mark.parametrize("fault", ["busy", "full"])
def test_storage_failure_never_publishes_intent_and_rolls_back(
    context: Context, fault: str, tmp_path: Path
) -> None:
    c = context
    other = sqlite3.connect(tmp_path / "review.sqlite3", isolation_level=None)
    try:
        if fault == "busy":
            other.execute("BEGIN IMMEDIATE")
        else:
            # Inject SQLITE_FULL after the record insert; never exhaust the host disk.
            c.journal._connection = FullConnection(c.journal._connection, commit=False)  # type: ignore[assignment]
        with pytest.raises((ProviderUnavailableError, VerificationFailedError)):
            c.bridge.prepare_create(c.credential, c.plan, c.lease)
    finally:
        if other.in_transaction:
            other.execute("ROLLBACK")
        other.close()
    assert c.journal._connection.execute("SELECT count(*) FROM ownership").fetchone()[0] == 0
    assert c.journal._connection.execute("SELECT count(*) FROM events").fetchone()[0] == 0


def test_uncertain_commit_requires_pinned_reopen_and_quarantine(
    context: Context, tmp_path: Path
) -> None:
    c = context
    store_id = c.journal.store_id
    c.journal._connection = FaultConnection(c.journal._connection, commit=True)  # type: ignore[assignment]
    with pytest.raises(ProviderUnavailableError):
        c.bridge.prepare_create(c.credential, c.plan, c.lease)
    with pytest.raises(ProviderUnavailableError):
        c.bridge.recovery_status(c.credential, c.lease.lease_id)
    reopened = SQLiteOwnershipJournal(tmp_path / "review.sqlite3", expected_store_id=store_id)
    try:
        session = reopened.claim()
        record = reopened.load(session, "A", "worker", c.lease.lease_id)
        assert record.state == "QUARANTINED" and record.commands_sealed
        assert len(reopened.events(session, "A", "worker")) == 2
    finally:
        reopened.close()


@pytest.mark.parametrize(
    "update",
    [
        {"dispatch": "enabled"},
        {"execution": "enabled"},
        {"credential_recovery": "provided"},
        {"commands_sealed": True},
        {"cleanup_verified": True},
        {"revision": True},
        {"token_digest": "f" * 64},
    ],
)
def test_receipt_cannot_claim_dispatch_credentials_or_inconsistent_state(
    context: Context, update: dict[str, object]
) -> None:
    c = context
    c.bridge.prepare_create(c.credential, c.plan, c.lease)
    receipt = c.bridge.recovery_status(c.credential, c.lease.lease_id)
    with pytest.raises(ValueError):
        BridgeReceipt.model_validate(receipt.model_dump() | update)


def test_start_intent_review_is_bound_to_observed_resource_and_current_revision(
    context: Context,
) -> None:
    c = context
    c.bridge.prepare_create(c.credential, c.plan, c.lease)
    c.observer.state, c.observer.resource_id, c.observer.creation_settled = (
        "CREATED",
        uuid4().hex,
        True,
    )
    record = c.bridge.confirm(c.credential, c.lease, revision=1)
    intent = c.bridge.prepare_start(c.credential, c.lease, revision=record.revision)
    assert c.bridge.review_intent(c.credential, intent).effect == "START"
    c.observer.state = "RUNNING"
    c.bridge.confirm(c.credential, c.lease, revision=intent.record.revision)
    with pytest.raises(VerificationFailedError):
        c.bridge.review_intent(c.credential, intent)


@pytest.mark.parametrize("operation", ["status", "reconcile"])
def test_terminal_reads_cannot_publish_after_credential_loss(
    context: Context, operation: str
) -> None:
    c = context
    c.bridge.prepare_create(c.credential, c.plan, c.lease)
    c.observer.state = "ABSENT"
    c.observer.creation_settled = c.observer.no_descendants = True
    c.bridge.reconcile(c.credential, c.lease)
    original = c.journal.load

    def load(
        session: JournalSession, tenant_id: str, service_id: str, lease_id: str
    ) -> OwnershipRecord:
        record = original(session, tenant_id, service_id, lease_id)
        c.auth.replace(())
        return record

    c.journal.load = load  # type: ignore[method-assign]
    with pytest.raises(ForbiddenError):
        if operation == "status":
            c.bridge.recovery_status(c.credential, c.lease.lease_id)
        else:
            c.bridge.reconcile(c.credential, c.lease)


@pytest.mark.asyncio
async def test_tiny_request_budget_fails_before_transport(context: Context) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise AssertionError("No wire call expected")

    async with MockBridgeWireClient(
        httpx.MockTransport(handler), limits=BridgeWireLimits(max_request_bytes=1)
    ) as client:
        with pytest.raises(BudgetExceededError):
            await client.request("prepare_create", create_payload(context), context.credential)


@pytest.mark.asyncio
async def test_response_budget_loss_does_not_revert_commit_or_retry(context: Context) -> None:
    c = context
    server = MockBridgeWireServer(c.bridge, limits=BridgeWireLimits(max_response_bytes=1))
    async with MockBridgeWireClient(httpx.MockTransport(server.handle_request)) as client:
        with pytest.raises(VerificationFailedError):
            await client.request("prepare_create", create_payload(c), c.credential)
    assert c.bridge.recovery_status(c.credential, c.lease.lease_id).revision == 1
    assert len(c.journal.events(c.bridge.session, "A", "worker")) == 1


@pytest.mark.asyncio
async def test_unexpected_storage_exception_has_fixed_safe_wire_error(context: Context) -> None:
    from aegis.core.errors import InternalError

    c = context

    def reserve(session: JournalSession, record: OwnershipRecord, actor: str) -> OwnershipRecord:
        raise OSError("private path and credential " + c.credential.get_secret_value())

    c.journal.reserve = reserve  # type: ignore[method-assign]
    response = await MockBridgeWireServer(c.bridge).handle_request(
        httpx.Request(
            "POST",
            "http://bridge.invalid/v1/bridge/prepare_create",
            json=wire_request(c),
            headers={"Authorization": "Bearer " + c.credential.get_secret_value()},
        )
    )
    assert response.status_code == 500
    assert response.json()["error"] == InternalError().to_dict()
    assert "private" not in response.text
    assert c.credential.get_secret_value() not in response.text

    async def broken_transport(request: httpx.Request) -> httpx.Response:
        raise OSError("private transport fault " + c.credential.get_secret_value())

    async with MockBridgeWireClient(httpx.MockTransport(broken_transport)) as client:
        with pytest.raises(ProviderUnavailableError) as error:
            await client.request("status", {"lease_id": c.lease.lease_id}, c.credential)
        assert "private" not in str(error.value)
        assert c.credential.get_secret_value() not in str(error.value)


def test_fence_exhaustion_does_not_overflow_or_reset_authority(context: Context) -> None:
    c = context
    c.journal._connection.execute("UPDATE journal_meta SET fence=?", (2**63 - 1,))
    with pytest.raises(BudgetExceededError):
        c.journal.claim()
    assert (
        c.journal._connection.execute("SELECT fence FROM journal_meta").fetchone()[0] == 2**63 - 1
    )
