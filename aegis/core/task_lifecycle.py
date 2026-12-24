"""Scoped lifecycle metadata, optimistic updates and mandatory completion verification."""

from hashlib import sha256
from typing import Annotated, Literal, Protocol, Self

from pydantic import Field, JsonValue, StringConstraints, model_validator

from aegis.core.contracts import SHA256, Contract, Identifier, Principal, TaskRequest, TaskState
from aegis.core.errors import ErrorCode
from aegis.core.json import canonical_json
from aegis.core.prompts import PromptReference
from aegis.core.verification import VerificationStatus, verification_principal_hash

type LifecycleID = Annotated[
    str, StringConstraints(strict=True, min_length=1, max_length=128, pattern=r"^\S+$")
]
type LifecycleOperation = Literal["submit", "read", "advance", "cancel", "complete"]
type LifecycleCommandKind = Literal[
    "STARTED", "VERIFYING", "STOPPED", "FAILED", "CANCELLED", "BUDGET_EXCEEDED"
]
type LifecycleEventKind = (
    LifecycleCommandKind | Literal["SUBMITTED", "VERIFIED", "INCOMPLETE", "VERIFICATION_FAILED"]
)
type LifecycleRevision = Annotated[int, Field(strict=True, ge=0, le=63)]


def lifecycle_digest(value: object) -> str:
    payload = value.model_dump(mode="json") if isinstance(value, Contract) else value
    return sha256(canonical_json(payload).encode()).hexdigest()


def lifecycle_principal_hash(principal: Principal) -> str:
    return verification_principal_hash(principal)


class TaskKey(Contract):
    tenant_id: LifecycleID
    user_id: LifecycleID
    task_id: LifecycleID


class LifecycleModelPin(Contract):
    provider: LifecycleID
    model: LifecycleID
    revision: LifecycleID


class TaskManifest(Contract):
    task: TaskRequest = Field(repr=False)
    prompt: PromptReference
    model: LifecycleModelPin
    config_hash: SHA256
    snapshot_checksum: SHA256
    verifier_version: Identifier

    @model_validator(mode="after")
    def explicit_snapshot(self) -> Self:
        if self.task.snapshot_id is None:
            raise ValueError("Lifecycle tasks require an explicit snapshot pin")
        return self


class LifecycleLimits(Contract):
    max_records: Annotated[int, Field(strict=True, ge=1, le=1024)] = 128
    max_events: Annotated[int, Field(strict=True, ge=2, le=64)] = 64
    max_manifest_chars: Annotated[int, Field(strict=True, ge=1, le=131072)] = 32768
    max_candidate_chars: Annotated[int, Field(strict=True, ge=1, le=131072)] = 32768
    operation_timeout_seconds: Annotated[float, Field(strict=True, gt=0, le=180)] = 5.0


class LifecycleCommand(Contract):
    expected_revision: LifecycleRevision
    kind: LifecycleCommandKind
    error_code: ErrorCode | None = None

    @model_validator(mode="after")
    def explicit_failure(self) -> Self:
        if (self.kind == "FAILED") != (self.error_code is not None):
            raise ValueError("Only an explicit FAILED command supplies an error code")
        if self.error_code == ErrorCode.BUDGET_EXCEEDED:
            raise ValueError("Budget exhaustion uses its own terminal command")
        return self


class LifecycleVerification(Contract):
    manifest_hash: SHA256
    principal_hash: SHA256
    candidate_hash: SHA256
    verifier_version: Identifier
    reference_hash: SHA256
    revision: Annotated[int, Field(strict=True, ge=0)]
    verdict: VerificationStatus


class LifecycleCandidate(Contract):
    data: dict[str, JsonValue] = Field(repr=False)


def lifecycle_target(current: TaskState | None, kind: LifecycleEventKind) -> TaskState:
    active = {TaskState.QUEUED, TaskState.RUNNING, TaskState.VERIFYING}
    allowed: tuple[set[TaskState | None], TaskState]
    rules: dict[LifecycleEventKind, tuple[set[TaskState | None], TaskState]] = {
        "SUBMITTED": ({None}, TaskState.QUEUED),
        "STARTED": ({TaskState.QUEUED}, TaskState.RUNNING),
        "VERIFYING": ({TaskState.RUNNING}, TaskState.VERIFYING),
        "STOPPED": ({TaskState.RUNNING, TaskState.VERIFYING}, TaskState.PARTIAL),
        "FAILED": (set(active), TaskState.FAILED),
        "CANCELLED": (set(active), TaskState.CANCELLED),
        "BUDGET_EXCEEDED": (set(active), TaskState.BUDGET_EXCEEDED),
        "VERIFIED": ({TaskState.VERIFYING}, TaskState.SUCCEEDED),
        "INCOMPLETE": ({TaskState.VERIFYING}, TaskState.PARTIAL),
        "VERIFICATION_FAILED": ({TaskState.VERIFYING}, TaskState.FAILED),
    }
    allowed = rules[kind]
    if current not in allowed[0]:
        raise ValueError("Unsupported lifecycle transition or terminal task")
    return allowed[1]


class LifecycleEvent(Contract):
    sequence: Annotated[int, Field(strict=True, ge=1, le=64)]
    previous: TaskState | None
    state: TaskState
    kind: LifecycleEventKind
    actor_hash: SHA256
    error_code: ErrorCode | None = None

    @model_validator(mode="after")
    def valid_transition(self) -> Self:
        if lifecycle_target(self.previous, self.kind) != self.state:
            raise ValueError("Event state differs from its transition")
        fixed = {
            "BUDGET_EXCEEDED": ErrorCode.BUDGET_EXCEEDED,
            "VERIFICATION_FAILED": ErrorCode.VERIFICATION_FAILED,
        }
        if self.kind == "FAILED":
            if self.error_code is None or self.error_code == ErrorCode.BUDGET_EXCEEDED:
                raise ValueError("Failure requires a non-budget safe code")
        elif self.error_code != fixed.get(self.kind):
            raise ValueError("Event error code differs from its transition")
        return self


class TaskRecord(Contract):
    schema_version: Literal["task-lifecycle-v1"] = "task-lifecycle-v1"
    key: TaskKey
    manifest: TaskManifest = Field(repr=False)
    manifest_hash: SHA256
    revision: LifecycleRevision
    state: TaskState
    events: Annotated[tuple[LifecycleEvent, ...], Field(min_length=1, max_length=64)]
    verification: LifecycleVerification | None = None
    result: dict[str, JsonValue] | None = Field(default=None, repr=False)

    @model_validator(mode="after")
    def coherent_snapshot(self) -> Self:
        task = self.manifest.task
        if (
            (self.key.tenant_id, self.key.user_id, self.key.task_id)
            != (task.tenant_id, task.user_id, task.task_id)
            or self.manifest_hash != lifecycle_digest(self.manifest)
            or len(self.events) != self.revision + 1
        ):
            raise ValueError("Record must bind immutable task pins and revision history")
        previous: TaskState | None = None
        for number, event in enumerate(self.events, 1):
            if event.sequence != number or event.previous != previous:
                raise ValueError("Lifecycle events must form one contiguous chain")
            previous = event.state
        if self.events[0].kind != "SUBMITTED" or previous != self.state:
            raise ValueError("Record state must match submitted-to-current history")
        expected_verdict = {
            "VERIFIED": "PASSED",
            "INCOMPLETE": "INCOMPLETE",
            "VERIFICATION_FAILED": "FAILED",
        }.get(self.events[-1].kind)
        proof = self.verification
        if expected_verdict is None:
            if proof is not None:
                raise ValueError("Only verifier completion records may carry a verdict")
        elif (
            proof is None
            or proof.verdict != expected_verdict
            or proof.manifest_hash != self.manifest_hash
            or proof.verifier_version != self.manifest.verifier_version
            or proof.principal_hash != self.events[-1].actor_hash
        ):
            raise ValueError("Completion must bind the mandatory verifier outcome and actor")
        if self.state == TaskState.SUCCEEDED:
            if (
                self.result is None
                or proof is None
                or lifecycle_digest(self.result) != proof.candidate_hash
            ):
                raise ValueError("Success requires the exact verified candidate")
        elif self.result is not None:
            raise ValueError("Unverified candidate data cannot be published")
        return self


class TaskLifecyclePolicy(Protocol):
    def authorize(
        self, operation: LifecycleOperation, key: TaskKey, principal: Principal
    ) -> None: ...


class TaskCompletionVerifier(Protocol):
    async def verify(
        self, manifest: TaskManifest, candidate: dict[str, JsonValue], principal: Principal
    ) -> LifecycleVerification: ...

    def check(
        self, proof: LifecycleVerification, manifest: TaskManifest, principal: Principal
    ) -> None:
        """Reauthorize current source access and check exact verdict/pin binding."""
        ...


class TaskRepository(Protocol):
    @property
    def limits(self) -> LifecycleLimits: ...

    async def create(self, record: TaskRecord) -> TaskRecord: ...
    async def load(self, key: TaskKey) -> TaskRecord | None: ...
    async def compare_and_swap(
        self, record: TaskRecord, *, expected_revision: int
    ) -> TaskRecord: ...
