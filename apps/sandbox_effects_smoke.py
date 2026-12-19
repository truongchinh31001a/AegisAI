"""Offline durable fake-effect example: lost reply, pinned reopen and fact-only recovery."""

import asyncio
from datetime import UTC, datetime, timedelta
from pathlib import Path
from secrets import token_urlsafe
from tempfile import TemporaryDirectory
from uuid import uuid4

from pydantic import JsonValue, SecretStr

from aegis.core.errors import ForbiddenError, ProviderUnavailableError, VerificationFailedError
from aegis.core.json import canonical_json
from aegis.core.sandbox_bridge import BridgeIdentity
from aegis.core.sandbox_effects import (
    AuthorityCheck,
    EffectAdmission,
    FakeEffectConsumerConfig,
    FakeEffectReceipt,
)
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
from apps.sandbox_runtime_smoke import mock_design
from apps.sandbox_smoke import demo_policy, demo_principal, demo_spec


class _LostReplyFakeBackend(SQLiteFakeEffectBackend):
    async def apply(
        self, admission: EffectAdmission, authorize: AuthorityCheck
    ) -> FakeEffectReceipt:
        await super().apply(admission, authorize)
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
        policy_version="effects-v1",
        scopes=("launcher:run", "launcher:cleanup"),
        not_before=now - timedelta(seconds=1),
        expires_at=now + timedelta(minutes=5),
    )
    auth = MockBridgeAuthenticator((MockBridgeCredential(secret=credential, identity=identity),))
    policy = InMemoryBridgePolicy(
        BridgePolicyConfig(
            policy_version="effects-v1",
            grants=(
                BridgeRunGrant(
                    service_id="mock-worker", tenant_id="A", plan_checksum=plan.checksum
                ),
            ),
        )
    )
    observer = MockOwnershipObserver()
    lease = RuntimeLease(
        runtime_instance_id=uuid4().hex,
        lease_id=uuid4().hex,
        ownership_token=uuid4().hex,
        plan_checksum=plan.checksum,
    )
    config = FakeEffectConsumerConfig(consumer_id="offline-demo")
    with TemporaryDirectory(prefix="aegis-fake-effects-") as folder:
        path = Path(folder) / "metadata.sqlite3"
        journal = SQLiteFakeEffectJournal(path, create=True)
        pin = journal.store_id
        try:
            bridge = AuthenticatedBridgeDesign(
                journal=journal,
                authenticator=auth,
                policy=policy,
                observer=observer,
                clock=lambda: now,
            )
            intent = bridge.prepare_create(credential, plan, lease)
            consumer = FakeEffectConsumer(
                bridge=bridge,
                journal=journal,
                backend=_LostReplyFakeBackend(journal),
                config=config,
            )
            try:
                await consumer.consume(credential, intent)
            except ProviderUnavailableError:
                pass
            else:
                raise VerificationFailedError()
        finally:
            journal.close()
        journal = SQLiteFakeEffectJournal(path, expected_store_id=pin)
        try:
            bridge = AuthenticatedBridgeDesign(
                journal=journal,
                authenticator=auth,
                policy=policy,
                observer=observer,
                clock=lambda: now,
            )
            consumer = FakeEffectConsumer(
                bridge=bridge,
                journal=journal,
                backend=SQLiteFakeEffectBackend(journal),
                config=config,
            )
            recovered = consumer.recover(credential, lease, "CREATE")
            try:
                await consumer.consume(credential, intent)
            except (ForbiddenError, VerificationFailedError):
                replay_blocked = True
            else:
                raise VerificationFailedError()
            ownership = bridge.recovery_status(credential, lease.lease_id)
        finally:
            journal.close()
    return {
        "mode": "offline-durable-fake-effects",
        "execution": "disabled",
        "backend": "synthetic-only",
        "lost_reply": True,
        "recovered_outcome": recovered.state,
        "ownership": ownership.state,
        "replay_blocked": replay_blocked,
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
