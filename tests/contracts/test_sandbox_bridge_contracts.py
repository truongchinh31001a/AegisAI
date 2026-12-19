"""P4-05 design contracts, not TLS/JWT or real ownership attestation."""

from datetime import UTC, datetime, timedelta
from hashlib import sha256

import pytest
from pydantic import ValidationError

from aegis.core.sandbox_bridge import (
    BridgeIdentity,
    BridgeIntent,
    JournalSession,
    OwnershipObservation,
    OwnershipRecord,
    OwnershipStoreConfig,
    validate_ownership_transition,
)
from aegis.core.sandbox_runtime import RuntimeLease


def record() -> OwnershipRecord:
    return OwnershipRecord(
        store_id="a" * 32,
        lease_id="b" * 32,
        runtime_instance_id="c" * 32,
        token_digest=sha256(("d" * 32).encode()).hexdigest(),
        service_id="worker",
        tenant_id="A",
        user_id="user",
        task_id="task",
        execution_id="exec",
        snapshot_id="S1",
        plan_checksum="a" * 64,
        profile_checksum="b" * 64,
        request_checksum="c" * 64,
        state="CREATE_PENDING",
        revision=1,
        writer_fence=1,
    )


@pytest.mark.parametrize(
    "changes",
    [
        {"state": "CLEANED"},
        {"state": "CREATED"},
        {"state": "RUNNING"},
        {"commands_sealed": True},
        {"cleanup_verified": True},
        {"revision": 0},
        {"writer_fence": 0},
        {"resource_id": "f" * 32},
        {"tenant_id": ""},
        {"service_id": "x" * 129},
        {"raw_token": "not-allowed"},
        {"store_id": "bad"},
    ],
)
def test_ownership_state_and_metadata_shapes_reject_unsafe_records(
    changes: dict[str, object],
) -> None:
    with pytest.raises(ValidationError):
        OwnershipRecord.model_validate(record().model_dump() | changes)


@pytest.mark.parametrize(
    "changes",
    [
        {"tenant_id": "B"},
        {"service_id": "other"},
        {"store_id": "f" * 32},
        {"token_digest": "f" * 64},
        {"plan_checksum": "f" * 64},
        {"request_checksum": "f" * 64},
        {"profile_checksum": "f" * 64},
        {"revision": 1},
        {"revision": 3},
        {"writer_fence": 0},
    ],
)
def test_transitions_cannot_replace_authority_or_skip_revision(changes: dict[str, object]) -> None:
    before = record()
    after = before.model_copy(
        update={"state": "QUARANTINED", "commands_sealed": True, "revision": 2, **changes}
    )
    with pytest.raises(ValueError):
        validate_ownership_transition(before, after)


def test_terminal_cleanup_and_resource_identity_cannot_be_reused() -> None:
    before = record().model_copy(update={"state": "CREATED", "resource_id": "e" * 32})
    with pytest.raises(ValueError):
        validate_ownership_transition(
            before,
            before.model_copy(
                update={"state": "START_PENDING", "revision": 2, "resource_id": "f" * 32}
            ),
        )
    clean = before.model_copy(
        update={"state": "CLEANED", "commands_sealed": True, "cleanup_verified": True}
    )
    with pytest.raises(ValueError):
        validate_ownership_transition(clean, clean.model_copy(update={"revision": 2}))


@pytest.mark.parametrize("kind", ["enabled", "effect", "store", "fence", "token", "generation"])
def test_inert_intent_cannot_change_store_lease_or_enable_dispatch(kind: str) -> None:
    r = record()
    lease = RuntimeLease(
        lease_id=r.lease_id,
        runtime_instance_id=r.runtime_instance_id,
        ownership_token="d" * 32,
        plan_checksum=r.plan_checksum,
    )
    data = {
        "effect": "CREATE",
        "session": JournalSession(store_id=r.store_id, fence=1),
        "record": r,
        "lease": lease,
    }
    if kind == "enabled":
        data["execution"] = "enabled"
    elif kind == "effect":
        data["effect"] = "START"
    elif kind == "store":
        data["session"] = JournalSession(store_id="f" * 32, fence=1)
    elif kind == "fence":
        data["session"] = JournalSession(store_id=r.store_id, fence=2)
    else:
        data["lease"] = lease.model_copy(
            update={"ownership_token" if kind == "token" else "runtime_instance_id": "f" * 32}
        )
    with pytest.raises(ValidationError):
        BridgeIntent.model_validate(data)


@pytest.mark.parametrize(
    "changes",
    [
        {"issuer": "client-issuer"},
        {"audience": "other-service"},
        {"evidence": "verified-mtls"},
        {"scopes": ("admin",)},
        {"scopes": ("launcher:run", "launcher:run")},
        {"expires_at": datetime(2026, 1, 1)},
        {"expires_at": datetime(2025, 1, 1, tzinfo=UTC)},
        {"tenant_id": ""},
    ],
)
def test_identity_constructor_cannot_claim_production_auth_or_invalid_claims(
    changes: dict[str, object],
) -> None:
    now = datetime(2026, 1, 1, tzinfo=UTC)
    with pytest.raises(ValidationError):
        BridgeIdentity.model_validate(
            {
                "service_id": "worker",
                "tenant_id": "A",
                "credential_id": "c",
                "policy_version": "v1",
                "not_before": now,
                "expires_at": now + timedelta(minutes=1),
            }
            | changes
        )


@pytest.mark.parametrize(
    "changes", [{"max_records": 0}, {"max_records": 129}, {"max_events": 0}, {"max_events": 4097}]
)
def test_store_capacity_is_explicitly_bounded(changes: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        OwnershipStoreConfig.model_validate(changes)


def test_mock_observer_cannot_claim_absence_with_a_foreign_resource_or_real_proof() -> None:
    r = record()
    data = {
        "session": JournalSession(store_id=r.store_id, fence=1),
        "lease_id": r.lease_id,
        "runtime_instance_id": r.runtime_instance_id,
        "plan_checksum": r.plan_checksum,
        "revision": 1,
        "state": "ABSENT",
    }
    for changes in (
        {"resource_id": "f" * 32},
        {"evidence": "observed-docker"},
        {"no_descendants": "true"},
    ):
        with pytest.raises(ValidationError):
            OwnershipObservation.model_validate(data | changes)
