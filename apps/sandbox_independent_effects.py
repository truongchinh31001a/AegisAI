"""Explicit two-store fake composition: backend quiesce precedes journal takeover."""

import asyncio
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from secrets import token_urlsafe
from tempfile import TemporaryDirectory
from threading import Lock
from uuid import uuid4

from pydantic import JsonValue, SecretStr

from aegis.core.contracts import validate_contract
from aegis.core.errors import InvalidInputError, ProviderUnavailableError, VerificationFailedError
from aegis.core.json import canonical_json
from aegis.core.sandbox_backend import (
    BackendFence,
    BackendObservation,
    BackendRecord,
    IndependentFakeBackend,
)
from aegis.core.sandbox_bridge import (
    BridgeAuthenticator,
    BridgeIdentity,
    BridgePolicy,
    OwnershipObserver,
)
from aegis.core.sandbox_effects import AuthorityCheck, FakeEffectConsumerConfig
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
from apps.adapters.sandbox_coordinator_sqlite import SQLiteBootstrapCoordinator
from apps.adapters.sandbox_independent_journal import SQLiteIndependentEffectJournal
from apps.sandbox_runtime_smoke import mock_design
from apps.sandbox_smoke import demo_policy, demo_principal, demo_spec

_BOOTSTRAP_LOCK = Lock()  # Legacy local-only path; explicit coordinator spans processes.


@dataclass(frozen=True)
class IndependentComposition:
    bridge: AuthenticatedBridgeDesign
    consumer: IndependentFakeEffectConsumer
    fence: BackendFence


def compose_independent_effects(
    *,
    journal: SQLiteIndependentEffectJournal,
    backend: IndependentFakeBackend,
    authenticator: BridgeAuthenticator,
    policy: BridgePolicy,
    observer: OwnershipObserver,
    clock: Callable[[], datetime],
    config: FakeEffectConsumerConfig,
    coordinator: SQLiteBootstrapCoordinator | None = None,
) -> IndependentComposition:
    config = validate_contract(FakeEffectConsumerConfig, config)
    if coordinator is not None:
        if not isinstance(coordinator, SQLiteBootstrapCoordinator) or not isinstance(
            backend, SQLiteIndependentFakeBackend
        ):
            raise InvalidInputError()
        coordinator.bind(backend.backend_id, journal.store_id)
        if backend.journal_store_id != journal.store_id or journal.backend_id != backend.backend_id:
            raise VerificationFailedError()

    def check() -> None:
        if coordinator is not None:
            coordinator.check()

    with _BOOTSTRAP_LOCK if coordinator is None else coordinator.hold():
        check()
        sealed = backend.quiesce()  # If this fails, ownership takeover MUST NOT begin.
        check()
        bridge = AuthenticatedBridgeDesign(
            journal=journal,
            authenticator=authenticator,
            policy=policy,
            observer=observer,
            clock=clock,
        )
        check()
        fence = backend.activate(sealed, bridge.session)
        check()
        consumer = IndependentFakeEffectConsumer(
            bridge=bridge, journal=journal, backend=backend, fence=fence, config=config
        )
        return IndependentComposition(bridge, consumer, fence)


class _LostReplyBackend(SQLiteIndependentFakeBackend):
    async def apply(
        self,
        credential: SecretStr,
        fence: BackendFence,
        lease: RuntimeLease,
        ticket: BackendRecord,
        check: AuthorityCheck,
    ) -> BackendObservation:
        await super().apply(credential, fence, lease, ticket, check)
        raise ProviderUnavailableError()


async def run_smoke() -> dict[str, JsonValue]:
    now = datetime.now(UTC)
    plan = SandboxPlanner(mock_design().profile, policy=demo_policy()).plan(
        demo_spec(), (), demo_principal()
    )
    credential = SecretStr(token_urlsafe(32))
    identity = BridgeIdentity(
        service_id="mock-worker",
        tenant_id="A",
        credential_id="ephemeral",
        policy_version="independent-v1",
        scopes=("launcher:run", "launcher:cleanup"),
        not_before=now - timedelta(seconds=1),
        expires_at=now + timedelta(minutes=5),
    )
    auth = MockBridgeAuthenticator((MockBridgeCredential(secret=credential, identity=identity),))
    policy = InMemoryBridgePolicy(
        BridgePolicyConfig(
            policy_version="independent-v1",
            grants=(
                BridgeRunGrant(
                    service_id="mock-worker", tenant_id="A", plan_checksum=plan.checksum
                ),
            ),
        )
    )
    observer = MockOwnershipObserver()
    config = FakeEffectConsumerConfig(consumer_id="independent-demo")
    backend_id = uuid4().hex
    with TemporaryDirectory(prefix="aegis-independent-") as folder:
        journal_path, backend_path = (
            Path(folder) / "journal.sqlite3",
            Path(folder) / "backend.sqlite3",
        )
        journal = SQLiteIndependentEffectJournal(journal_path, backend_id=backend_id, create=True)
        journal_id = journal.store_id
        coordinator_path = Path(folder) / "coordinator.sqlite3"
        coordinator = SQLiteBootstrapCoordinator(
            coordinator_path, backend_id=backend_id, journal_store_id=journal_id, create=True
        )
        coordinator_id = coordinator.coordinator_id
        backend: SQLiteIndependentFakeBackend = _LostReplyBackend(
            backend_path,
            backend_id=backend_id,
            journal_store_id=journal_id,
            authenticator=auth,
            policy=policy,
            clock=lambda: now,
            create=True,
        )
        try:
            first = compose_independent_effects(
                journal=journal,
                backend=backend,
                authenticator=auth,
                policy=policy,
                observer=observer,
                clock=lambda: now,
                config=config,
                coordinator=coordinator,
            )
            lease = RuntimeLease(
                runtime_instance_id=uuid4().hex,
                lease_id=uuid4().hex,
                ownership_token=uuid4().hex,
                plan_checksum=plan.checksum,
            )
            intent = first.bridge.prepare_create(credential, plan, lease)
            try:
                await first.consumer.consume(credential, intent)
            except ProviderUnavailableError:
                pass
            else:
                raise VerificationFailedError()
            journal.close()
            independent = backend.lookup(credential, first.fence, lease, "CREATE")
        finally:
            journal.close()
            backend.close()
            coordinator.close()
        journal = SQLiteIndependentEffectJournal(
            journal_path, backend_id=backend_id, expected_store_id=journal_id
        )
        backend = SQLiteIndependentFakeBackend(
            backend_path,
            backend_id=backend_id,
            journal_store_id=journal_id,
            authenticator=auth,
            policy=policy,
            clock=lambda: now,
        )
        coordinator = SQLiteBootstrapCoordinator(
            coordinator_path,
            backend_id=backend_id,
            journal_store_id=journal_id,
            expected_coordinator_id=coordinator_id,
        )
        try:
            second = compose_independent_effects(
                journal=journal,
                backend=backend,
                authenticator=auth,
                policy=policy,
                observer=observer,
                clock=lambda: now,
                config=config,
                coordinator=coordinator,
            )
            result = second.consumer.recover(credential, lease, "CREATE")
            ownership = second.bridge.recovery_status(credential, lease.lease_id)
        finally:
            journal.close()
            backend.close()
            coordinator.close()
    return {
        "mode": "offline-independent-fake-backend",
        "execution": "disabled",
        "independent_lookup_with_journal_closed": independent.state == "APPLIED",
        "recovered_outcome": result.journal.state,
        "ownership": ownership.state,
        "backend_epoch_advanced": second.fence.epoch > first.fence.epoch,
        "bootstrap_coordination": "sqlite-local-interprocess",
        "production_auth": "NOT_IMPLEMENTED",
        "real_backend_fencing": "NOT_IMPLEMENTED",
        "daemon_connected": False,
        "code_executed": False,
        "isolation": "NOT_RUN",
    }


def main() -> None:
    print(canonical_json(asyncio.run(run_smoke())))


if __name__ == "__main__":
    main()
