"""Offline bridge/journal demonstration. Only temporary metadata files are written."""

from datetime import UTC, datetime, timedelta
from pathlib import Path
from secrets import token_urlsafe
from tempfile import TemporaryDirectory
from uuid import uuid4

from pydantic import JsonValue, SecretStr

from aegis.core.json import canonical_json
from aegis.core.sandbox_bridge import BridgeIdentity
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


def run_smoke() -> dict[str, JsonValue]:
    now = datetime.now(UTC)
    plan = SandboxPlanner(mock_design().profile, policy=demo_policy()).plan(
        demo_spec(), (), demo_principal()
    )
    identity = BridgeIdentity(
        service_id="mock-worker",
        tenant_id="A",
        credential_id="ephemeral",
        policy_version="bridge-v1",
        scopes=("launcher:run", "launcher:cleanup"),
        not_before=now - timedelta(seconds=1),
        expires_at=now + timedelta(minutes=5),
    )
    credential = SecretStr(token_urlsafe(32))
    authenticator = MockBridgeAuthenticator(
        (MockBridgeCredential(secret=credential, identity=identity),)
    )
    policy = InMemoryBridgePolicy(
        BridgePolicyConfig(
            policy_version="bridge-v1",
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
    with TemporaryDirectory(prefix="aegis-bridge-design-") as folder:
        path = Path(folder) / "ownership.sqlite3"
        journal = SQLiteOwnershipJournal(path, create=True)
        store_id = journal.store_id
        try:
            first = AuthenticatedBridgeDesign(
                journal=journal,
                authenticator=authenticator,
                policy=policy,
                observer=observer,
                clock=lambda: now,
            )
            intent = first.prepare_create(credential, plan, lease)
        finally:
            journal.close()
        journal = SQLiteOwnershipJournal(path, expected_store_id=store_id)
        try:
            reopened = AuthenticatedBridgeDesign(
                journal=journal,
                authenticator=authenticator,
                policy=policy,
                observer=observer,
                clock=lambda: now,
            )
            pending = journal.load(reopened.session, "A", "mock-worker", lease.lease_id)
            observer.state = "ABSENT"
            observer.creation_settled = observer.no_descendants = True
            cleaned = reopened.reconcile(credential, lease)
            events = journal.events(reopened.session, "A", "mock-worker")
        finally:
            journal.close()
    return {
        "mode": "offline-bridge-design",
        "execution": intent.execution,
        "authentication": "synthetic-auth-port",
        "production_auth": "NOT_IMPLEMENTED",
        "journal": "local-sqlite-reference",
        "before_reopen": intent.record.state,
        "after_reopen": pending.state,
        "after_mock_proof": cleaned.state,
        "writer_fence_advanced": reopened.session.fence > first.session.fence,
        "metadata_events": len(events),
        "daemon_connected": False,
        "code_executed": False,
        "isolation": "NOT_RUN",
    }


def main() -> None:
    print(canonical_json(run_smoke()))


if __name__ == "__main__":
    main()
