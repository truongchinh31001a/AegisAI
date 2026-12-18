"""Bounded scripted fake. Code is opaque: never parsed, compiled or executed."""

import asyncio
from collections import deque
from collections.abc import Sequence
from hashlib import sha256
from typing import Annotated, Literal, Protocol

from pydantic import Field

from aegis.core.contracts import Contract, Identifier, Principal, validate_contract
from aegis.core.errors import (
    AegisError,
    BudgetExceededError,
    ErrorCode,
    ForbiddenError,
    InvalidInputError,
    ProviderUnavailableError,
    VerificationFailedError,
)
from aegis.core.json import canonical_json
from aegis.core.mcp import MCPDataRef, MCPDataResolver, MCPResolvedData
from aegis.core.sandbox import (
    ExecutionArtifact,
    ExecutionReason,
    ExecutionResult,
    ExecutionSpec,
    SandboxAuthorization,
    SandboxPath,
    SandboxPolicy,
    SandboxText,
)


class FakeArtifact(Contract):
    path: SandboxPath
    content: SandboxText = Field(repr=False)
    mime_type: Literal["text/plain", "text/csv", "application/json"] = "text/plain"


class FakeExecution(Contract):
    """Trusted fixture, independent of submitted code; resource values are synthetic."""

    outcome: Literal["success", "nonzero_exit", "executor_error"] = "success"
    delay_seconds: Annotated[float, Field(strict=True, ge=0, le=60)] = 0.0
    stdout: SandboxText = Field(default="", repr=False)
    stderr: SandboxText = Field(default="", repr=False)
    artifacts: Annotated[tuple[FakeArtifact, ...], Field(max_length=32)] = ()
    simulated_cpu_seconds: Annotated[float, Field(strict=True, ge=0, le=300)] = 0.0
    simulated_memory_bytes: Annotated[int, Field(strict=True, ge=0, le=1_073_741_824)] = 0
    simulated_processes: Annotated[int, Field(strict=True, ge=0, le=1024)] = 0


class FakeSandboxConfig(Contract):
    max_concurrent_runs: Annotated[int, Field(strict=True, ge=1, le=8)] = 1
    max_script_entries: Annotated[int, Field(strict=True, ge=1, le=128)] = 32
    max_events: Annotated[int, Field(strict=True, ge=1, le=128)] = 32
    max_script_bytes: Annotated[int, Field(strict=True, ge=0, le=8_388_608)] = 1_048_576


class FakeSandboxEvent(Contract):
    execution_id: Identifier
    outcome: Literal["SUCCEEDED", "FAILED", "TIMED_OUT", "LIMIT_EXCEEDED", "CANCELLED", "REJECTED"]
    error_code: ErrorCode | None = None


def _utf8(value: str) -> bytes:
    try:
        return value.encode("utf-8")
    except UnicodeError:
        raise InvalidInputError() from None


def _clip(value: str, limit: int) -> str:
    return _utf8(value)[:limit].decode("utf-8", errors="ignore")


class FakeSandboxExecutor:
    """One attempt, no filesystem/process/network access, no resource measurements.

    Real asyncio deadlines cover input resolution and the scripted delay. Scripted
    CPU/memory/PID observations test quota decisions only. A bounded event ledger
    contains no code, input bodies, stdout/stderr or artifact content. A fresh
    instance belongs to one event loop; concurrent calls fail fast at capacity.
    """

    def __init__(
        self,
        script: Sequence[FakeExecution],
        *,
        policy: SandboxPolicy,
        resolver: MCPDataResolver | None = None,
        config: FakeSandboxConfig | None = None,
    ) -> None:
        self._config = validate_contract(
            FakeSandboxConfig, FakeSandboxConfig() if config is None else config
        )
        if len(script) > self._config.max_script_entries:
            raise InvalidInputError()
        self._script = deque(validate_contract(FakeExecution, item) for item in script)
        # Reject invalid Unicode in trusted fixtures before accepting any runs.
        script_bytes = 0
        for step in self._script:
            for text in (step.stdout, step.stderr, *(a.content for a in step.artifacts)):
                script_bytes += len(_utf8(text))
            script_bytes += sum(len(_utf8(a.path)) for a in step.artifacts)
        if script_bytes > self._config.max_script_bytes:
            raise InvalidInputError()
        self._policy = policy
        self._resolver = resolver
        self._events: deque[FakeSandboxEvent] = deque(maxlen=self._config.max_events)
        self._active_runs = 0
        self._dispatched_runs = 0

    @property
    def active_runs(self) -> int:
        return self._active_runs

    @property
    def dispatched_runs(self) -> int:
        return self._dispatched_runs

    @property
    def remaining_steps(self) -> int:
        return len(self._script)

    @property
    def events(self) -> tuple[FakeSandboxEvent, ...]:
        return tuple(self._events)

    def _fence(
        self, spec: ExecutionSpec, principal: Principal, stamp: SandboxAuthorization
    ) -> None:
        current = validate_contract(SandboxAuthorization, self._policy.authorize(spec, principal))
        if current != stamp:
            raise ForbiddenError()

    async def run(
        self, spec: ExecutionSpec, approved_input_refs: tuple[MCPDataRef, ...], principal: Principal
    ) -> ExecutionResult:
        spec = validate_contract(ExecutionSpec, spec)
        principal = validate_contract(Principal, principal)
        if not isinstance(approved_input_refs, tuple) or len(approved_input_refs) > 16:
            raise InvalidInputError()
        refs = tuple(validate_contract(MCPDataRef, ref) for ref in approved_input_refs)
        stamp = validate_contract(SandboxAuthorization, self._policy.authorize(spec, principal))
        if any(
            ref.tenant_id != spec.tenant_id
            or ref.snapshot_id != spec.snapshot_id
            or ref.policy_version != spec.policy_version
            for ref in refs
        ):
            raise ForbiddenError()
        if len({ref.ref_id for ref in refs}) != len(refs):
            raise InvalidInputError()
        if refs and self._resolver is None:
            raise InvalidInputError()
        checksum = sha256(
            _utf8(
                canonical_json(
                    {
                        "spec": spec.model_dump(mode="json"),
                        "input_refs": [ref.model_dump(mode="json") for ref in refs],
                    }
                )
            )
        ).hexdigest()
        if self._active_runs >= self._config.max_concurrent_runs:
            raise BudgetExceededError()
        self._active_runs += 1

        def result(
            status: Literal["SUCCEEDED", "FAILED", "TIMED_OUT", "LIMIT_EXCEEDED"],
            reason: ExecutionReason,
            *,
            error: ErrorCode | None = None,
            exit_code: int | None = None,
            stdout: str = "",
            stderr: str = "",
            truncated: bool = False,
            artifacts: tuple[ExecutionArtifact, ...] = (),
        ) -> ExecutionResult:
            return ExecutionResult(
                execution_id=spec.execution_id,
                task_id=spec.task_id,
                tenant_id=spec.tenant_id,
                snapshot_id=spec.snapshot_id,
                policy_version=spec.policy_version,
                request_checksum=checksum,
                status=status,
                reason=reason,
                error_code=error,
                exit_code=exit_code,
                stdout=stdout,
                stderr=stderr,
                output_truncated=truncated,
                artifacts=artifacts,
            )

        try:
            async with asyncio.timeout(spec.limits.timeout_seconds) as deadline:
                if len(_utf8(spec.code)) > spec.limits.max_code_bytes:
                    output = result("LIMIT_EXCEEDED", "CODE_LIMIT", error=ErrorCode.BUDGET_EXCEEDED)
                elif sum(ref.size_bytes for ref in refs) > spec.limits.max_input_bytes:
                    output = result(
                        "LIMIT_EXCEEDED", "INPUT_LIMIT", error=ErrorCode.BUDGET_EXCEEDED
                    )
                else:
                    await self._resolve(spec, refs, principal, stamp)
                    self._fence(spec, principal, stamp)
                    if not self._script:
                        raise ProviderUnavailableError()
                    step = self._script.popleft()
                    self._dispatched_runs += 1
                    await asyncio.sleep(step.delay_seconds)
                    self._fence(spec, principal, stamp)
                    # Materialized input is not authority. Re-resolve all refs
                    # before publication to catch original MCP grant changes.
                    await self._resolve(spec, refs, principal, stamp)
                    self._fence(spec, principal, stamp)
                    output = self._complete(spec, step, result)
                self._fence(spec, principal, stamp)
                # A synchronous injected port may delay the loop's cancellation
                # callback. Never publish success after an elapsed deadline.
                expires = deadline.when()
                if expires is not None and asyncio.get_running_loop().time() >= expires:
                    raise TimeoutError()
            self._events.append(
                FakeSandboxEvent(
                    execution_id=spec.execution_id,
                    outcome=output.status,
                    error_code=output.error_code,
                )
            )
            return output
        except TimeoutError:
            self._events.append(
                FakeSandboxEvent(
                    execution_id=spec.execution_id,
                    outcome="TIMED_OUT",
                    error_code=ErrorCode.TIMEOUT,
                )
            )
            return result("TIMED_OUT", "DEADLINE", error=ErrorCode.TIMEOUT)
        except asyncio.CancelledError:
            self._events.append(
                FakeSandboxEvent(execution_id=spec.execution_id, outcome="CANCELLED")
            )
            raise
        except AegisError as exc:
            self._events.append(
                FakeSandboxEvent(
                    execution_id=spec.execution_id, outcome="REJECTED", error_code=exc.code
                )
            )
            raise
        except Exception:
            self._events.append(
                FakeSandboxEvent(
                    execution_id=spec.execution_id,
                    outcome="FAILED",
                    error_code=ErrorCode.INTERNAL_ERROR,
                )
            )
            return result("FAILED", "EXECUTOR_ERROR", error=ErrorCode.INTERNAL_ERROR)
        finally:
            # Only in-memory leases are owned here. No container/process/temp files
            # exist, and no async cleanup can itself be interrupted by cancellation.
            self._active_runs -= 1

    async def _resolve(
        self,
        spec: ExecutionSpec,
        refs: tuple[MCPDataRef, ...],
        principal: Principal,
        stamp: SandboxAuthorization,
    ) -> None:
        for ref in refs:
            self._fence(spec, principal, stamp)
            assert self._resolver is not None
            resolved = validate_contract(
                MCPResolvedData,
                await self._resolver.resolve_data(
                    ref, principal, timeout_seconds=spec.limits.timeout_seconds
                ),
            ).model_copy(deep=True)
            self._fence(spec, principal, stamp)
            payload = _utf8(canonical_json(resolved.data))
            if (
                resolved.reference != ref
                or len(payload) != ref.size_bytes
                or sha256(payload).hexdigest() != ref.checksum
            ):
                raise VerificationFailedError()
            # Materialized data is intentionally not passed to an execution engine.

    def _complete(
        self, spec: ExecutionSpec, step: FakeExecution, result: "_ResultFactory"
    ) -> ExecutionResult:
        limits = spec.limits
        stdout = _clip(step.stdout, limits.max_stdout_bytes)
        stderr = _clip(step.stderr, limits.max_stderr_bytes)
        truncated = stdout != step.stdout or stderr != step.stderr
        reason: ExecutionReason | None = None
        if step.simulated_cpu_seconds > limits.cpu_seconds:
            reason = "CPU_LIMIT"
        elif step.simulated_memory_bytes > limits.memory_bytes:
            reason = "MEMORY_LIMIT"
        elif step.simulated_processes > limits.max_processes:
            reason = "PROCESS_LIMIT"
        elif stdout != step.stdout:
            reason = "STDOUT_LIMIT"
        elif stderr != step.stderr:
            reason = "STDERR_LIMIT"
        elif len(step.artifacts) > limits.max_artifacts:
            reason = "ARTIFACT_COUNT_LIMIT"
        elif (
            any(len(_utf8(a.content)) > limits.max_artifact_bytes for a in step.artifacts)
            or sum(len(_utf8(a.content)) for a in step.artifacts) > limits.max_total_artifact_bytes
        ):
            reason = "ARTIFACT_SIZE_LIMIT"
        if reason is not None:
            return result(
                "LIMIT_EXCEEDED",
                reason,
                error=ErrorCode.BUDGET_EXCEEDED,
                stdout=stdout,
                stderr=stderr,
                truncated=truncated,
            )
        if step.outcome != "success":
            return result(
                "FAILED",
                "NONZERO_EXIT" if step.outcome == "nonzero_exit" else "EXECUTOR_ERROR",
                error=ErrorCode.INTERNAL_ERROR,
                exit_code=1 if step.outcome == "nonzero_exit" else None,
                stdout=stdout,
                stderr=stderr,
            )
        if len({a.path.casefold() for a in step.artifacts}) != len(step.artifacts):
            raise VerificationFailedError()
        artifacts = tuple(
            ExecutionArtifact(
                id=sha256(f"{spec.execution_id}/{a.path}".encode()).hexdigest(),
                tenant_id=spec.tenant_id,
                task_id=spec.task_id,
                path_ref=a.path,
                mime_type=a.mime_type,
                content=a.content,
                size_bytes=len(_utf8(a.content)),
                checksum=sha256(_utf8(a.content)).hexdigest(),
            )
            for a in step.artifacts
        )
        return result(
            "SUCCEEDED", "COMPLETED", exit_code=0, stdout=stdout, stderr=stderr, artifacts=artifacts
        )


# Keep the result builder local to each invocation, so concurrent runs cannot
# overwrite one another's provenance or output.
class _ResultFactory(Protocol):
    def __call__(
        self,
        status: Literal["SUCCEEDED", "FAILED", "TIMED_OUT", "LIMIT_EXCEEDED"],
        reason: ExecutionReason,
        *,
        error: ErrorCode | None = None,
        exit_code: int | None = None,
        stdout: str = "",
        stderr: str = "",
        truncated: bool = False,
        artifacts: tuple[ExecutionArtifact, ...] = (),
    ) -> ExecutionResult: ...
