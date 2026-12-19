"""Independent synthetic backend authority/evidence; no real execution capability."""

from typing import Annotated, Literal, Protocol, Self

from pydantic import Field, SecretStr, model_validator

from aegis.core.contracts import Contract, validate_contract
from aegis.core.sandbox_bridge import BridgeScope, JournalSession, OwnershipRecord
from aegis.core.sandbox_effects import (
    AuthorityCheck,
    EffectAdmission,
    EffectJournal,
    EffectKind,
    FakeEffectReceipt,
    receipt_matches,
)
from aegis.core.sandbox_runtime import RuntimeID, RuntimeLease


class BackendFence(Contract):
    execution: Literal["disabled"] = "disabled"
    mode: Literal["synthetic-only"] = "synthetic-only"
    backend_id: RuntimeID
    journal_store_id: RuntimeID
    epoch: Annotated[int, Field(strict=True, ge=1)]
    journal_fence: Annotated[int, Field(strict=True, ge=0)]
    phase: Literal["SEALED", "ACTIVE"]

    @model_validator(mode="after")
    def active_binding(self) -> Self:
        if self.phase == "ACTIVE" and self.journal_fence == 0:
            raise ValueError("Activation requires an explicit ownership session")
        return self


def effect_binding(admission: EffectAdmission) -> EffectAdmission:
    """Identity projection, not a claim that the journal is currently ADMITTED."""
    admission = validate_contract(EffectAdmission, admission)
    return EffectAdmission.model_validate(
        admission.model_dump()
        | {
            "state": "ADMITTED",
            "revision": 1,
            "outcome": None,
        }
    )


class BackendRecord(Contract):
    schema_version: Literal["independent-fake-record-v1"] = "independent-fake-record-v1"
    execution: Literal["disabled"] = "disabled"
    backend_id: RuntimeID
    issued_epoch: Annotated[int, Field(strict=True, ge=1)]
    binding: EffectAdmission = Field(repr=False)
    state: Literal["REGISTERED", "IN_FLIGHT", "APPLIED", "ABORTED"]
    revision: Annotated[int, Field(strict=True, ge=1, le=3)]
    receipt: FakeEffectReceipt | None = None

    @model_validator(mode="after")
    def record_shape(self) -> Self:
        if self.binding != effect_binding(self.binding):
            raise ValueError("Backend binding must contain only issued effect identity")
        revisions = {"REGISTERED": {1}, "IN_FLIGHT": {2}, "APPLIED": {3}, "ABORTED": {1, 2, 3}}
        if self.revision not in revisions[self.state] or (self.state == "APPLIED") != (
            self.receipt is not None
        ):
            raise ValueError("Backend record state/revision/receipt mismatch")
        if self.receipt is not None and not receipt_matches(self.binding, self.receipt):
            raise ValueError("Backend receipt must bind the original effect")
        return self


def validate_backend_transition(before: BackendRecord, after: BackendRecord) -> None:
    mutable = {"state", "revision", "receipt"}
    graph = {
        "REGISTERED": {"IN_FLIGHT", "ABORTED"},
        "IN_FLIGHT": {"APPLIED", "ABORTED"},
        "APPLIED": set(),
        "ABORTED": set(),
    }
    if (
        before.model_dump(exclude=mutable) != after.model_dump(exclude=mutable)
        or after.revision != before.revision + 1
        or after.state not in graph[before.state]
    ):
        raise ValueError("Backend identity and terminal outcomes cannot change")


class BackendObservation(Contract):
    evidence: Literal["independent-fake-backend-v1"] = "independent-fake-backend-v1"
    fence: BackendFence
    lease_id: RuntimeID
    effect: EffectKind
    state: Literal["UNKNOWN", "REGISTERED", "IN_FLIGHT", "APPLIED", "ABORTED"]
    record: BackendRecord | None = Field(default=None, repr=False)

    @model_validator(mode="after")
    def scoped_fact(self) -> Self:
        r = self.record
        if self.state == "UNKNOWN":
            if r is not None:
                raise ValueError("Unknown is not evidence of absence")
        elif r is None or (
            r.state != self.state
            or r.backend_id != self.fence.backend_id
            or r.issued_epoch > self.fence.epoch
            or r.binding.effect != self.effect
            or r.binding.ownership.lease_id != self.lease_id
            or r.binding.session.store_id != self.fence.journal_store_id
            or r.binding.session.fence > self.fence.journal_fence
        ):
            raise ValueError("Observation must bind backend, fence and registered lease/effect")
        return self


class IndependentEffectResult(Contract):
    execution: Literal["disabled"] = "disabled"
    journal: EffectAdmission
    backend: BackendObservation

    @model_validator(mode="after")
    def acknowledged_fact(self) -> Self:
        record = self.backend.record
        if (
            record is None
            or self.journal.state not in {"APPLIED", "ABORTED"}
            or self.journal.state != self.backend.state
            or effect_binding(self.journal) != record.binding
            or self.journal.outcome != record.receipt
        ):
            raise ValueError("Journal acknowledgement must match the independent backend fact")
        return self


class IndependentBackendConfig(Contract):
    max_commands: Annotated[int, Field(strict=True, ge=1, le=256)] = 64
    max_epochs: Annotated[int, Field(strict=True, ge=1, le=128)] = 32


class IndependentEffectJournal(EffectJournal, Protocol):
    def acknowledge_backend(
        self,
        session: JournalSession,
        owner: OwnershipRecord,
        admission: EffectAdmission,
        observation: BackendObservation,
    ) -> EffectAdmission: ...


class IndependentFakeBackend(Protocol):
    @property
    def mode(self) -> Literal["synthetic-only"]: ...

    def quiesce(self) -> BackendFence: ...
    def activate(self, fence: BackendFence, session: JournalSession) -> BackendFence: ...

    def register(
        self,
        credential: SecretStr,
        fence: BackendFence,
        lease: RuntimeLease,
        admission: EffectAdmission,
        check: AuthorityCheck,
    ) -> BackendRecord: ...

    async def apply(
        self,
        credential: SecretStr,
        fence: BackendFence,
        lease: RuntimeLease,
        ticket: BackendRecord,
        check: AuthorityCheck,
    ) -> BackendObservation: ...

    def lookup(
        self,
        credential: SecretStr,
        fence: BackendFence,
        lease: RuntimeLease,
        effect: EffectKind,
        scope: BridgeScope = "launcher:cleanup",
    ) -> BackendObservation: ...

    def close_effect(
        self,
        credential: SecretStr,
        fence: BackendFence,
        lease: RuntimeLease,
        admission: EffectAdmission,
    ) -> BackendObservation: ...
