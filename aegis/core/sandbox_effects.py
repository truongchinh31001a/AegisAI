"""Durable synthetic-effect contracts; no executable payload or real dispatch capability."""

from collections.abc import Callable
from typing import Annotated, Literal, Protocol, Self

from pydantic import Field, model_validator

from aegis.core.contracts import SHA256, Contract
from aegis.core.sandbox_bridge import BridgeIntent, BridgeName, JournalSession, OwnershipRecord
from aegis.core.sandbox_runtime import RuntimeID

type EffectKind = Literal["CREATE", "START"]
type EffectState = Literal["ADMITTED", "DISPATCHING", "UNKNOWN", "APPLIED", "ABORTED"]
type AuthorityCheck = Callable[[], None]


class FakeEffectReceipt(Contract):
    evidence: Literal["synthetic-effect-only"] = "synthetic-effect-only"
    execution: Literal["disabled"] = "disabled"
    effect_id: RuntimeID
    effect: EffectKind
    store_id: RuntimeID
    lease_id: RuntimeID
    runtime_instance_id: RuntimeID
    plan_checksum: SHA256
    writer_fence: Annotated[int, Field(strict=True, ge=1)]
    ownership_revision: Annotated[int, Field(strict=True, ge=1)]
    resource_id: RuntimeID


class EffectAdmission(Contract):
    """Internal persisted snapshot: never a public receipt or a bearer capability."""

    schema_version: Literal["fake-effect-admission-v1"] = "fake-effect-admission-v1"
    execution: Literal["disabled"] = "disabled"
    mode: Literal["synthetic-only"] = "synthetic-only"
    effect_id: RuntimeID
    effect: EffectKind
    consumer_id: BridgeName
    session: JournalSession
    ownership: OwnershipRecord = Field(repr=False)
    state: EffectState = "ADMITTED"
    revision: Annotated[int, Field(strict=True, ge=1, le=4)] = 1
    outcome: FakeEffectReceipt | None = None

    @model_validator(mode="after")
    def binding(self) -> Self:
        revisions: dict[str, set[int]] = {
            "ADMITTED": {1},
            "DISPATCHING": {2},
            "UNKNOWN": {3},
            "APPLIED": {3, 4},
            "ABORTED": {2, 3, 4},
        }
        if (
            self.ownership.state
            != ("CREATE_PENDING" if self.effect == "CREATE" else "START_PENDING")
            or self.ownership.store_id != self.session.store_id
            or self.ownership.writer_fence != self.session.fence
            or (self.state == "APPLIED") != (self.outcome is not None)
            or self.revision not in revisions[self.state]
        ):
            raise ValueError("Admission must bind pending ownership and its outcome")
        if self.outcome is not None and not receipt_matches(self, self.outcome):
            raise ValueError("Synthetic outcome must match the admitted effect")
        return self


def ownership_origin_matches(issued: OwnershipRecord, current: OwnershipRecord) -> bool:
    mutable = {
        "state",
        "revision",
        "writer_fence",
        "resource_id",
        "commands_sealed",
        "cleanup_verified",
    }
    return issued.model_dump(exclude=mutable) == current.model_dump(exclude=mutable) and (
        issued.resource_id is None or issued.resource_id == current.resource_id
    )


def receipt_matches(admission: EffectAdmission, receipt: FakeEffectReceipt) -> bool:
    owner = admission.ownership
    return (
        receipt.effect_id == admission.effect_id
        and receipt.effect == admission.effect
        and receipt.store_id == admission.session.store_id
        and receipt.writer_fence == admission.session.fence
        and receipt.lease_id == owner.lease_id
        and receipt.runtime_instance_id == owner.runtime_instance_id
        and receipt.plan_checksum == owner.plan_checksum
        and receipt.ownership_revision == owner.revision
        and (admission.effect == "CREATE" or receipt.resource_id == owner.resource_id)
    )


def validate_effect_transition(before: EffectAdmission, after: EffectAdmission) -> None:
    mutable = {"state", "revision", "outcome"}
    graph: dict[str, set[str]] = {
        "ADMITTED": {"DISPATCHING", "ABORTED"},
        "DISPATCHING": {"APPLIED", "UNKNOWN", "ABORTED"},
        "UNKNOWN": {"APPLIED", "ABORTED"},
        "APPLIED": set(),
        "ABORTED": set(),
    }
    if (
        before.model_dump(exclude=mutable) != after.model_dump(exclude=mutable)
        or after.revision != before.revision + 1
        or after.state not in graph[before.state]
    ):
        raise ValueError("Effect identity and terminal outcomes cannot be replayed or retargeted")


class FakeEffectConsumerConfig(Contract):
    consumer_id: BridgeName
    operation_timeout_seconds: Annotated[float, Field(strict=True, gt=0, le=5)] = 1.0


class EffectJournal(Protocol):
    def load_effect(
        self, session: JournalSession, owner: OwnershipRecord, effect: EffectKind
    ) -> EffectAdmission: ...

    def admit_effect(
        self,
        session: JournalSession,
        intent: BridgeIntent,
        consumer_id: str,
        authorize: AuthorityCheck,
    ) -> EffectAdmission: ...

    def begin_effect(
        self, session: JournalSession, admission: EffectAdmission, authorize: AuthorityCheck
    ) -> EffectAdmission: ...

    def complete_effect(
        self, session: JournalSession, admission: EffectAdmission, receipt: FakeEffectReceipt
    ) -> EffectAdmission: ...

    def abandon_effect(self, session: JournalSession, admission: EffectAdmission) -> None: ...

    def recover_effect(
        self,
        session: JournalSession,
        owner: OwnershipRecord,
        effect: EffectKind,
        authorize: AuthorityCheck,
    ) -> EffectAdmission: ...


class FakeEffectBackend(Protocol):
    @property
    def mode(self) -> Literal["synthetic-only"]: ...

    async def apply(
        self, admission: EffectAdmission, authorize: AuthorityCheck
    ) -> FakeEffectReceipt: ...
