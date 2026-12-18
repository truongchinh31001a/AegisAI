"""Internal sandbox ports and bounded envelopes; declarations do not prove isolation."""

import re
from hashlib import sha256
from typing import Annotated, Literal, Protocol, Self

from pydantic import (
    AfterValidator,
    Field,
    StrictBool,
    StringConstraints,
    field_validator,
    model_validator,
)

from aegis.core.contracts import (
    SHA256,
    Artifact,
    Contract,
    Identifier,
    NonNegativeInt,
    Principal,
)
from aegis.core.errors import ErrorCode
from aegis.core.mcp import MCPDataRef


def _relative_artifact_path(value: str) -> str:
    # Portable logical names only. No filesystem access or symlink resolution.
    reserved = {
        "CON",
        "PRN",
        "AUX",
        "NUL",
        *(f"COM{i}" for i in range(1, 10)),
        *(f"LPT{i}" for i in range(1, 10)),
    }
    if any(
        not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,79}", part)
        or part.endswith(".")
        or part.split(".")[0].upper() in reserved
        for part in value.split("/")
    ):
        raise ValueError("Artifact name must be a portable relative path")
    return value


type SandboxPath = Annotated[
    str,
    StringConstraints(strict=True, min_length=1, max_length=240),
    AfterValidator(_relative_artifact_path),
]
type SandboxText = Annotated[str, StringConstraints(strict=True, max_length=65_536)]


class SandboxLimits(Contract):
    """Hard envelope ceilings. CPU/RAM/PID limits are simulated by the fake only."""

    timeout_seconds: Annotated[float, Field(strict=True, gt=0, le=30)] = 30.0
    cpu_seconds: Annotated[float, Field(strict=True, gt=0, le=30)] = 10.0
    memory_bytes: Annotated[int, Field(strict=True, ge=1, le=536_870_912)] = 268_435_456
    max_processes: Annotated[int, Field(strict=True, ge=1, le=16)] = 4
    max_code_bytes: Annotated[int, Field(strict=True, ge=1, le=65_536)] = 16_384
    max_input_bytes: Annotated[int, Field(strict=True, ge=2, le=4_194_304)] = 1_048_576
    max_stdout_bytes: Annotated[int, Field(strict=True, ge=0, le=65_536)] = 16_384
    max_stderr_bytes: Annotated[int, Field(strict=True, ge=0, le=65_536)] = 16_384
    max_artifacts: Annotated[int, Field(strict=True, ge=0, le=16)] = 4
    max_artifact_bytes: Annotated[int, Field(strict=True, ge=0, le=1_048_576)] = 262_144
    max_total_artifact_bytes: Annotated[int, Field(strict=True, ge=0, le=4_194_304)] = 1_048_576


class ExecutionSpec(Contract):
    execution_id: Identifier
    task_id: Identifier
    user_id: Identifier
    tenant_id: Identifier
    snapshot_id: Identifier
    policy_version: Identifier
    language: Literal["python"] = "python"
    code: Annotated[str, StringConstraints(strict=True, min_length=1, max_length=65_536)] = Field(
        repr=False
    )
    network_enabled: Literal[False] = False
    limits: SandboxLimits = Field(default_factory=SandboxLimits)

    @field_validator("network_enabled", mode="before")
    @classmethod
    def network_is_disabled(cls, value: object) -> object:
        if value is not False:
            raise ValueError("Only disabled networking is supported")
        return value


class ExecutionArtifact(Artifact):
    """Fake UTF-8 payload plus checked metadata, not a published/downloadable file."""

    path_ref: SandboxPath
    mime_type: Literal["text/plain", "text/csv", "application/json"]
    content: SandboxText = Field(repr=False)
    size_bytes: Annotated[int, Field(strict=True, ge=0, le=1_048_576)]

    @model_validator(mode="after")
    def matches_content(self) -> Self:
        payload = self.content.encode("utf-8")
        if len(payload) != self.size_bytes or sha256(payload).hexdigest() != self.checksum:
            raise ValueError("Artifact content must match its size and checksum")
        return self


type ExecutionReason = Literal[
    "COMPLETED",
    "NONZERO_EXIT",
    "EXECUTOR_ERROR",
    "DEADLINE",
    "CPU_LIMIT",
    "MEMORY_LIMIT",
    "PROCESS_LIMIT",
    "INPUT_LIMIT",
    "CODE_LIMIT",
    "STDOUT_LIMIT",
    "STDERR_LIMIT",
    "ARTIFACT_COUNT_LIMIT",
    "ARTIFACT_SIZE_LIMIT",
]


class ExecutionResult(Contract):
    execution_id: Identifier
    task_id: Identifier
    tenant_id: Identifier
    snapshot_id: Identifier
    policy_version: Identifier
    request_checksum: SHA256
    backend: Literal["fake"] = "fake"
    status: Literal["SUCCEEDED", "FAILED", "TIMED_OUT", "LIMIT_EXCEEDED"]
    reason: ExecutionReason
    error_code: ErrorCode | None = None
    exit_code: Annotated[int, Field(strict=True, ge=0, le=255)] | None = None
    stdout: SandboxText = Field(default="", repr=False)
    stderr: SandboxText = Field(default="", repr=False)
    output_truncated: StrictBool = False
    artifacts: Annotated[tuple[ExecutionArtifact, ...], Field(max_length=16)] = ()

    @model_validator(mode="after")
    def consistent_outcome(self) -> Self:
        if any(len(text.encode("utf-8")) > 65_536 for text in (self.stdout, self.stderr)):
            raise ValueError("Output exceeds its hard byte ceiling")
        if self.status == "SUCCEEDED":
            if self.reason != "COMPLETED" or self.exit_code != 0 or self.error_code is not None:
                raise ValueError("Success requires a zero exit and no error")
        elif self.artifacts:
            raise ValueError("Failed execution cannot publish artifacts")
        if self.status == "FAILED":
            if self.error_code != ErrorCode.INTERNAL_ERROR or self.reason not in {
                "NONZERO_EXIT",
                "EXECUTOR_ERROR",
            }:
                raise ValueError("Failure requires a safe executor error")
            if (self.reason == "NONZERO_EXIT" and not self.exit_code) or (
                self.reason == "EXECUTOR_ERROR" and self.exit_code is not None
            ):
                raise ValueError("Exit code must agree with failure kind")
        if self.status == "TIMED_OUT" and (
            self.reason != "DEADLINE"
            or self.error_code != ErrorCode.TIMEOUT
            or self.exit_code is not None
        ):
            raise ValueError("Timeout cannot claim a process exit")
        if self.status == "LIMIT_EXCEEDED" and (
            not self.reason.endswith("_LIMIT")
            or self.error_code != ErrorCode.BUDGET_EXCEEDED
            or self.exit_code is not None
        ):
            raise ValueError("Limit outcome must identify its quota")
        if self.output_truncated and self.status != "LIMIT_EXCEEDED":
            raise ValueError("Truncated output cannot be successful")
        if len({a.path_ref.casefold() for a in self.artifacts}) != len(self.artifacts) or any(
            a.tenant_id != self.tenant_id or a.task_id != self.task_id for a in self.artifacts
        ):
            raise ValueError("Artifacts must have unique paths and match execution scope")
        return self


class SandboxAuthorization(Contract):
    revision: NonNegativeInt


class SandboxPolicy(Protocol):
    """Trusted policy port; compare authorization stamps across suspension points."""

    def authorize(self, spec: ExecutionSpec, principal: Principal) -> SandboxAuthorization: ...


class SandboxExecutor(Protocol):
    """No public identity input; the composition root supplies an authenticated principal.

    Refs are descriptors, never bearer capabilities. Cancellation propagates as
    asyncio.CancelledError after local cleanup. No automatic retries are implied.
    """

    async def run(
        self, spec: ExecutionSpec, approved_input_refs: tuple[MCPDataRef, ...], principal: Principal
    ) -> ExecutionResult: ...
