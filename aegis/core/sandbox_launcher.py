"""Design-only launcher intent. No runtime transport or execution capability."""

from hashlib import sha256
from typing import Annotated, Literal, Protocol, Self

from pydantic import Field, model_validator

from aegis.core.contracts import SHA256, Contract, Identifier, Principal
from aegis.core.json import canonical_json
from aegis.core.mcp import MCPDataRef
from aegis.core.sandbox import ExecutionSpec, SandboxAuthorization, SandboxLimits


class SandboxLaunchProfile(Contract):
    """Versioned resource intent; hardening settings have no caller override path."""

    profile_id: Literal["aegis-python-isolation"] = "aegis-python-isolation"
    version: Literal["v1"] = "v1"
    isolation: Literal["linux-private-no-network"] = "linux-private-no-network"
    uid: Annotated[int, Field(strict=True, ge=10_000, le=65_535)] = 10_001
    gid: Annotated[int, Field(strict=True, ge=10_000, le=65_535)] = 10_001
    cpu_millis: Annotated[int, Field(strict=True, ge=100, le=1000)] = 500
    workspace_bytes: Annotated[int, Field(strict=True, ge=1_048_576, le=33_554_432)] = 8_388_608
    tmp_bytes: Annotated[int, Field(strict=True, ge=1_048_576, le=16_777_216)] = 8_388_608
    shm_bytes: Annotated[int, Field(strict=True, ge=65_536, le=1_048_576)] = 1_048_576
    nofile: Annotated[int, Field(strict=True, ge=16, le=128)] = 64
    kill_grace_seconds: Annotated[float, Field(strict=True, gt=0, le=2)] = 2.0
    cleanup_timeout_seconds: Annotated[float, Field(strict=True, gt=0, le=5)] = 5.0
    max_limits: SandboxLimits = Field(default_factory=SandboxLimits)

    @model_validator(mode="after")
    def coherent_capacity(self) -> Self:
        validate_launch_capacity(self, self.max_limits)
        return self

    @property
    def checksum(self) -> str:
        return sha256(canonical_json(self.model_dump(mode="json")).encode("utf-8")).hexdigest()


def validate_launch_capacity(profile: SandboxLaunchProfile, limits: SandboxLimits) -> None:
    """Do not round CPU seconds or silently enlarge a requested resource budget."""
    if limits.cpu_seconds < 1 or not limits.cpu_seconds.is_integer():
        raise ValueError("This launch profile requires whole positive CPU seconds")
    if limits.memory_bytes < 67_108_864:
        raise ValueError("This launch profile requires at least 64 MiB declared memory")
    if profile.workspace_bytes + profile.tmp_bytes + profile.shm_bytes >= limits.memory_bytes:
        raise ValueError("Scratch allocations must fit inside declared memory")
    if (
        limits.max_code_bytes + limits.max_input_bytes + limits.max_total_artifact_bytes
        > profile.workspace_bytes
    ):
        raise ValueError("Workspace must cover declared staged bytes")


class SandboxLaunchScope(Contract):
    execution_id: Identifier
    task_id: Identifier
    user_id: Identifier
    tenant_id: Identifier
    snapshot_id: Identifier
    policy_version: Identifier


class SandboxLaunchPlan(Contract):
    """Preview metadata, never a permission to start or reuse materialized data."""

    mode: Literal["design-only"] = "design-only"
    execution: Literal["disabled"] = "disabled"
    scope: SandboxLaunchScope
    profile: SandboxLaunchProfile
    profile_checksum: SHA256
    limits: SandboxLimits
    authorization: SandboxAuthorization
    code_checksum: SHA256
    code_size_bytes: Annotated[int, Field(strict=True, ge=1, le=65_536)]
    request_checksum: SHA256
    input_refs: Annotated[tuple[MCPDataRef, ...], Field(max_length=16)] = Field(
        default=(), repr=False
    )

    @model_validator(mode="after")
    def consistent_intent(self) -> Self:
        validate_launch_capacity(self.profile, self.limits)
        if self.profile_checksum != self.profile.checksum:
            raise ValueError("Profile checksum mismatch")
        declared = self.limits.model_dump()
        maxima = self.profile.max_limits.model_dump()
        if any(declared[key] > maxima[key] for key in declared):
            raise ValueError("Requested limits exceed profile")
        if self.code_size_bytes > self.limits.max_code_bytes or (
            sum(ref.size_bytes for ref in self.input_refs) > self.limits.max_input_bytes
        ):
            raise ValueError("Declared payload exceeds limits")
        if len({r.ref_id for r in self.input_refs}) != len(self.input_refs):
            raise ValueError("Duplicate input refs")
        if any(
            r.tenant_id != self.scope.tenant_id
            or r.snapshot_id != self.scope.snapshot_id
            or r.policy_version != self.scope.policy_version
            for r in self.input_refs
        ):
            raise ValueError("Input scope mismatch")
        return self

    @property
    def checksum(self) -> str:
        return sha256(canonical_json(self.model_dump(mode="json")).encode("utf-8")).hexdigest()


class SandboxLaunchPlanner(Protocol):
    """Synchronous metadata planning only; no resolve, mount, create or start method."""

    def plan(
        self, spec: ExecutionSpec, approved_input_refs: tuple[MCPDataRef, ...], principal: Principal
    ) -> SandboxLaunchPlan: ...
