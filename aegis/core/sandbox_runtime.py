"""Restricted launcher lifecycle port. P4-03 evidence is explicitly mock-only."""

from typing import Annotated, Literal, Protocol, Self

from pydantic import Field, StrictBool, StringConstraints, model_validator

from aegis.core.contracts import SHA256, Contract
from aegis.core.errors import ErrorCode
from aegis.core.mcp import MCPResolvedData
from aegis.core.sandbox import ExecutionArtifact, SandboxText
from aegis.core.sandbox_launcher import SandboxLaunchPlan

type RuntimeID = Annotated[str, StringConstraints(strict=True, pattern=r"^[0-9a-f]{32}$")]
type RuntimeControl = Literal[
    "rootless-userns",
    "cgroupv2-cpu-memory-pids-swap",
    "seccomp",
    "no-new-privileges",
    "private-namespaces",
    "network-none",
    "readonly-root",
    "no-host-mounts-secrets-devices",
]
RUNTIME_CONTROLS: tuple[RuntimeControl, ...] = (
    "rootless-userns",
    "cgroupv2-cpu-memory-pids-swap",
    "seccomp",
    "no-new-privileges",
    "private-namespaces",
    "network-none",
    "readonly-root",
    "no-host-mounts-secrets-devices",
)


class RuntimeLease(Contract):
    runtime_instance_id: RuntimeID
    lease_id: RuntimeID
    ownership_token: RuntimeID = Field(repr=False)
    plan_checksum: SHA256


class RuntimeHandle(Contract):
    resource_id: RuntimeID
    lease: RuntimeLease = Field(repr=False)


class RuntimeReadiness(Contract):
    evidence: Literal["synthetic-mock"] = "synthetic-mock"
    runtime_instance_id: RuntimeID
    profile_checksum: SHA256
    image_digest: SHA256
    controls: tuple[RuntimeControl, ...]

    @model_validator(mode="after")
    def all_controls(self) -> Self:
        if len(self.controls) != len(RUNTIME_CONTROLS) or set(self.controls) != set(
            RUNTIME_CONTROLS
        ):
            raise ValueError("Every isolation control must be asserted by the mock")
        return self


class RuntimeInspection(RuntimeReadiness):
    handle: RuntimeHandle = Field(repr=False)
    state: Literal["CREATED", "RUNNING", "STOPPED"]


class RuntimeInput(Contract):
    code: Annotated[str, StringConstraints(strict=True, min_length=1, max_length=65_536)] = Field(
        repr=False
    )
    inputs: Annotated[tuple[MCPResolvedData, ...], Field(max_length=16)] = Field(
        default=(), repr=False
    )


class RuntimeSample(Contract):
    evidence: Literal["synthetic-mock"] = "synthetic-mock"
    state: Literal["RUNNING", "EXITED"]
    exit_code: Annotated[int, Field(strict=True, ge=-255, le=255)] | None = None
    stdout: SandboxText = Field(default="", repr=False)
    stderr: SandboxText = Field(default="", repr=False)
    cpu_seconds: Annotated[float, Field(strict=True, ge=0, le=360)] = 0.0
    peak_memory_bytes: Annotated[int, Field(strict=True, ge=0, le=4_294_967_296)] = 0
    peak_processes: Annotated[int, Field(strict=True, ge=0, le=4096)] = 0

    @model_validator(mode="after")
    def exit_matches_state(self) -> Self:
        if (self.state == "EXITED") != (self.exit_code is not None):
            raise ValueError("Exit code must agree with lifecycle state")
        return self


class RuntimePoll(RuntimeSample):
    handle: RuntimeHandle = Field(repr=False)
    sequence: Annotated[int, Field(strict=True, ge=1, le=1024)]


class RuntimeCollection(Contract):
    handle: RuntimeHandle = Field(repr=False)
    artifacts: Annotated[tuple[ExecutionArtifact, ...], Field(max_length=16)] = ()


class RuntimeOwnership(Contract):
    lease: RuntimeLease = Field(repr=False)
    state: Literal["ABSENT", "CREATED", "RUNNING", "STOPPED", "UNKNOWN"]
    handle: RuntimeHandle | None = Field(default=None, repr=False)
    no_descendants: StrictBool = False
    creation_settled: StrictBool = False

    @model_validator(mode="after")
    def consistent_owner(self) -> Self:
        if self.handle is not None and self.handle.lease != self.lease:
            raise ValueError("Ownership mismatch")
        if self.state in {"CREATED", "RUNNING", "STOPPED"} and self.handle is None:
            raise ValueError("A present resource needs a scoped handle")
        if self.state in {"ABSENT", "UNKNOWN"} and self.handle is not None:
            raise ValueError("Unlocated resources cannot supply a handle")
        if self.state == "RUNNING" and self.no_descendants:
            raise ValueError("Running resources cannot claim an empty process tree")
        return self


class RuntimeAck(Contract):
    handle: RuntimeHandle = Field(repr=False)


class RuntimeSupervisorConfig(Contract):
    max_concurrent_runs: Annotated[int, Field(strict=True, ge=1, le=8)] = 1
    max_records: Annotated[int, Field(strict=True, ge=1, le=128)] = 32
    max_events: Annotated[int, Field(strict=True, ge=1, le=256)] = 64
    max_polls: Annotated[int, Field(strict=True, ge=1, le=1024)] = 128
    poll_interval_seconds: Annotated[float, Field(strict=True, gt=0, le=1)] = 0.01


class RuntimeTaskBudget(Contract):
    remaining_seconds: Annotated[float, Field(strict=True, gt=0, le=180)]


class RuntimeSupervisionResult(Contract):
    backend: Literal["mock-launcher"] = "mock-launcher"
    plan_checksum: SHA256
    status: Literal["SUCCEEDED", "FAILED", "TIMED_OUT", "QUARANTINED"]
    error_code: ErrorCode | None = None
    cleanup_confirmed: StrictBool
    exit_code: Annotated[int, Field(strict=True, ge=-255, le=255)] | None = None
    stdout: SandboxText = Field(default="", repr=False)
    stderr: SandboxText = Field(default="", repr=False)
    output_truncated: StrictBool = False
    artifacts: Annotated[tuple[ExecutionArtifact, ...], Field(max_length=16)] = ()

    @model_validator(mode="after")
    def terminal_invariants(self) -> Self:
        if self.status == "SUCCEEDED":
            if (
                self.exit_code != 0
                or self.error_code is not None
                or not self.cleanup_confirmed
                or self.output_truncated
            ):
                raise ValueError("Success requires verified completion and cleanup")
        elif self.artifacts or self.error_code is None:
            raise ValueError("Non-success requires a safe error without artifacts")
        if (self.status == "QUARANTINED") == self.cleanup_confirmed:
            raise ValueError("Unconfirmed cleanup must quarantine")
        if self.status == "TIMED_OUT" and self.error_code != ErrorCode.TIMEOUT:
            raise ValueError("Timeout requires TIMEOUT")
        if self.status == "FAILED" and self.error_code == ErrorCode.TIMEOUT:
            raise ValueError("A cleaned timeout must have the timeout state")
        if len({a.id for a in self.artifacts}) != len(self.artifacts) or len(
            {a.path_ref.casefold() for a in self.artifacts}
        ) != len(self.artifacts):
            raise ValueError("Artifacts must have unique IDs and portable names")
        if any(len(s.encode("utf-8")) > 65_536 for s in (self.stdout, self.stderr)):
            raise ValueError("Output exceeds hard byte ceiling")
        return self


class SandboxRuntimeTransport(Protocol):
    """Application-owned restricted launcher, never a raw Docker/host interface.

    Calls must cooperate with cancellation and never spawn detached I/O. Unknown
    create outcomes are reconciled by lease; acknowledgements do not prove cleanup.
    P4-03 supplies only an HTTP mock implementation and synthetic assertions.
    """

    async def preflight(self, plan: SandboxLaunchPlan) -> RuntimeReadiness: ...
    async def create(self, lease: RuntimeLease, plan: SandboxLaunchPlan) -> RuntimeHandle: ...
    async def inspect(self, handle: RuntimeHandle) -> RuntimeInspection: ...
    async def stage(self, handle: RuntimeHandle, payload: RuntimeInput) -> RuntimeAck: ...
    async def start(self, handle: RuntimeHandle) -> RuntimeAck: ...
    async def poll(self, handle: RuntimeHandle) -> RuntimePoll: ...
    async def collect(self, handle: RuntimeHandle) -> RuntimeCollection: ...
    async def signal(
        self, handle: RuntimeHandle, signal: Literal["TERM", "KILL"]
    ) -> RuntimeAck: ...
    async def remove(self, handle: RuntimeHandle) -> RuntimeAck: ...
    # Atomically seal the lease against late create before reporting settled
    # absence. An empty lookup alone is not proof that an in-flight create ended.
    async def reconcile(self, lease: RuntimeLease) -> RuntimeOwnership: ...
