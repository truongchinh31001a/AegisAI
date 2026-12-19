"""Authenticated bridge design ports and metadata-only ownership journal contracts."""

from datetime import datetime
from hashlib import sha256
from typing import Annotated, Literal, Protocol, Self

from pydantic import AwareDatetime, Field, SecretStr, StrictBool, StringConstraints, model_validator

from aegis.core.contracts import SHA256, Contract
from aegis.core.sandbox_runtime import RuntimeID, RuntimeLease

type BridgeName = Annotated[
    str, StringConstraints(strict=True, min_length=1, max_length=128, pattern=r"^\S+$")
]
type BridgeScope = Literal["launcher:run", "launcher:cleanup"]
type OwnershipState = Literal[
    "CREATE_PENDING", "CREATED", "START_PENDING", "RUNNING", "SEALED", "QUARANTINED", "CLEANED"
]


class BridgeIdentity(Contract):
    """Internal verified service identity; client headers/constructors cannot authenticate."""

    evidence: Literal["synthetic-auth-port"] = "synthetic-auth-port"
    service_id: BridgeName
    tenant_id: BridgeName
    credential_id: BridgeName
    issuer: Literal["aegis-mock-issuer"] = "aegis-mock-issuer"
    audience: Literal["aegis-launcher-design"] = "aegis-launcher-design"
    policy_version: BridgeName
    scopes: tuple[BridgeScope, ...] = ()
    not_before: AwareDatetime
    expires_at: AwareDatetime

    @model_validator(mode="after")
    def interval(self) -> Self:
        if self.not_before >= self.expires_at or len(set(self.scopes)) != len(self.scopes):
            raise ValueError("Identity interval and scopes must be valid")
        return self


class JournalSession(Contract):
    store_id: RuntimeID
    fence: Annotated[int, Field(strict=True, ge=1)]


class OwnershipRecord(Contract):
    schema_version: Literal["ownership-record-v1"] = "ownership-record-v1"
    store_id: RuntimeID
    lease_id: RuntimeID
    runtime_instance_id: RuntimeID
    token_digest: SHA256 = Field(repr=False)
    service_id: BridgeName
    tenant_id: BridgeName
    user_id: BridgeName
    task_id: BridgeName
    execution_id: BridgeName
    snapshot_id: BridgeName
    plan_checksum: SHA256
    profile_checksum: SHA256
    request_checksum: SHA256
    state: OwnershipState
    revision: Annotated[int, Field(strict=True, ge=1)]
    writer_fence: Annotated[int, Field(strict=True, ge=1)]
    resource_id: RuntimeID | None = None
    commands_sealed: StrictBool = False
    cleanup_verified: StrictBool = False

    @model_validator(mode="after")
    def state_shape(self) -> Self:
        if (self.state in {"SEALED", "QUARANTINED", "CLEANED"}) != self.commands_sealed:
            raise ValueError("Sealed states cannot permit commands")
        if (self.state == "CLEANED") != self.cleanup_verified:
            raise ValueError("Only confirmed cleanup is terminal")
        if self.state in {"CREATED", "START_PENDING", "RUNNING"} and self.resource_id is None:
            raise ValueError("Known runtime state requires a bound resource")
        if self.state == "CREATE_PENDING" and self.resource_id is not None:
            raise ValueError("Creation intent cannot claim an observed resource")
        return self


class BridgeIntent(Contract):
    """Reviewable committed intent only; no caller can enable runtime dispatch."""

    execution: Literal["disabled"] = "disabled"
    effect: Literal["CREATE", "START"]
    session: JournalSession
    record: OwnershipRecord
    lease: RuntimeLease = Field(repr=False)

    @model_validator(mode="after")
    def bound_intent(self) -> Self:
        expected = "CREATE_PENDING" if self.effect == "CREATE" else "START_PENDING"
        if (
            self.record.state != expected
            or self.record.store_id != self.session.store_id
            or self.record.writer_fence != self.session.fence
            or self.lease.lease_id != self.record.lease_id
            or self.lease.runtime_instance_id != self.record.runtime_instance_id
            or self.lease.plan_checksum != self.record.plan_checksum
            or sha256(self.lease.ownership_token.encode("ascii")).hexdigest()
            != self.record.token_digest
        ):
            raise ValueError("Intent must bind a committed ownership transition")
        return self


class BridgeReceipt(Contract):
    """Wire-safe ownership metadata, no raw lease/token/digest/credential fields."""

    execution: Literal["disabled"] = "disabled"
    dispatch: Literal["disabled"] = "disabled"
    credential_recovery: Literal["not-provided"] = "not-provided"
    store_id: RuntimeID
    lease_id: RuntimeID
    runtime_instance_id: RuntimeID
    plan_checksum: SHA256
    state: OwnershipState
    revision: Annotated[int, Field(strict=True, ge=1)]
    writer_fence: Annotated[int, Field(strict=True, ge=1)]
    commands_sealed: StrictBool
    cleanup_verified: StrictBool

    @model_validator(mode="after")
    def consistent_state(self) -> Self:
        if (self.state == "CLEANED") != self.cleanup_verified or (
            self.state in {"SEALED", "QUARANTINED", "CLEANED"}
        ) != self.commands_sealed:
            raise ValueError("Receipt must agree with ownership state")
        return self


class BridgeLookup(Contract):
    lease_id: RuntimeID


class BridgeIntentReview(Contract):
    """Internal consumer-boundary recheck only; never a dispatch authorization."""

    decision: Literal["VALIDATED_NO_DISPATCH"] = "VALIDATED_NO_DISPATCH"
    effect: Literal["CREATE", "START"]
    receipt: BridgeReceipt

    @model_validator(mode="after")
    def pending_effect(self) -> Self:
        if self.receipt.state != ("CREATE_PENDING" if self.effect == "CREATE" else "START_PENDING"):
            raise ValueError("Review must match the pending effect")
        return self


def bridge_receipt(record: OwnershipRecord) -> BridgeReceipt:
    return BridgeReceipt.model_validate(
        record.model_dump(
            include={
                "store_id",
                "lease_id",
                "runtime_instance_id",
                "plan_checksum",
                "state",
                "revision",
                "writer_fence",
                "commands_sealed",
                "cleanup_verified",
            }
        )
    )


class OwnershipObservation(Contract):
    """Trusted observer port output in tests, never a user-submitted cleanup assertion."""

    evidence: Literal["synthetic-observer"] = "synthetic-observer"
    session: JournalSession
    lease_id: RuntimeID
    runtime_instance_id: RuntimeID
    plan_checksum: SHA256
    revision: Annotated[int, Field(strict=True, ge=1)]
    resource_id: RuntimeID | None = None
    state: Literal["CREATED", "RUNNING", "STOPPED", "ABSENT", "UNKNOWN"]
    creation_settled: StrictBool = False
    no_descendants: StrictBool = False

    @model_validator(mode="after")
    def observed_shape(self) -> Self:
        if self.state in {"CREATED", "RUNNING", "STOPPED"} and self.resource_id is None:
            raise ValueError("Observed resource identity is required")
        if self.state in {"ABSENT", "UNKNOWN"} and self.resource_id is not None:
            raise ValueError("Unlocated state cannot claim a resource")
        if self.state == "RUNNING" and self.no_descendants:
            raise ValueError("Running state cannot claim no descendants")
        return self


class OwnershipEvent(Contract):
    sequence: Annotated[int, Field(strict=True, ge=1)]
    lease_id: RuntimeID
    actor: BridgeName
    state: OwnershipState
    revision: Annotated[int, Field(strict=True, ge=1)]
    writer_fence: Annotated[int, Field(strict=True, ge=1)]


class OwnershipStoreConfig(Contract):
    max_records: Annotated[int, Field(strict=True, ge=1, le=128)] = 32
    max_events: Annotated[int, Field(strict=True, ge=1, le=4096)] = 512


class BridgeAuthenticator(Protocol):
    def authenticate(self, credential: SecretStr) -> BridgeIdentity: ...


class BridgePolicy(Protocol):
    def authorize_run(self, identity: BridgeIdentity, plan_checksum: str) -> None: ...
    def authorize_cleanup(self, identity: BridgeIdentity, record: OwnershipRecord) -> None: ...


class OwnershipObserver(Protocol):
    def observe(self, session: JournalSession, record: OwnershipRecord) -> OwnershipObservation: ...


class OwnershipJournal(Protocol):
    def claim(self) -> JournalSession: ...
    def reserve(
        self, session: JournalSession, record: OwnershipRecord, actor: str
    ) -> OwnershipRecord: ...
    def load(
        self, session: JournalSession, tenant_id: str, service_id: str, lease_id: str
    ) -> OwnershipRecord: ...
    def replace(
        self, session: JournalSession, expected_revision: int, record: OwnershipRecord, actor: str
    ) -> OwnershipRecord: ...


def validate_ownership_transition(before: OwnershipRecord, after: OwnershipRecord) -> None:
    mutable = {
        "state",
        "revision",
        "writer_fence",
        "resource_id",
        "commands_sealed",
        "cleanup_verified",
    }
    if before.model_dump(exclude=mutable) != after.model_dump(exclude=mutable):
        raise ValueError("Ownership/provenance cannot be replaced")
    if (
        after.revision != before.revision + 1
        or after.writer_fence < before.writer_fence
        or (before.resource_id is not None and after.resource_id != before.resource_id)
    ):
        raise ValueError("Resource, revision and fence must not regress")
    graph: dict[str, set[str]] = {
        "CREATE_PENDING": {"CREATED", "SEALED", "QUARANTINED"},
        "CREATED": {"START_PENDING", "SEALED", "QUARANTINED"},
        "START_PENDING": {"RUNNING", "SEALED", "QUARANTINED"},
        "RUNNING": {"SEALED", "QUARANTINED"},
        "SEALED": {"SEALED", "QUARANTINED", "CLEANED"},
        "QUARANTINED": {"SEALED", "QUARANTINED"},
        "CLEANED": set(),
    }
    if after.state not in graph[before.state]:
        raise ValueError("Ownership transition is not allowed")


def identity_is_current(identity: BridgeIdentity, now: datetime) -> bool:
    return identity.not_before <= now < identity.expires_at
