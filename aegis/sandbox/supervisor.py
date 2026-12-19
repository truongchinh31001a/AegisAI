"""Bounded restricted-launcher supervisor; only synthetic transports exist today."""

import asyncio
from collections import deque
from dataclasses import dataclass, field
from hashlib import sha256
from typing import Literal
from uuid import uuid4

from aegis.core.contracts import Contract, Principal, validate_contract
from aegis.core.errors import (
    AegisError,
    BudgetExceededError,
    ErrorCode,
    ForbiddenError,
    InvalidInputError,
    VerificationFailedError,
)
from aegis.core.json import canonical_json
from aegis.core.mcp import MCPDataRef, MCPDataResolver, MCPResolvedData
from aegis.core.sandbox import ExecutionArtifact, ExecutionSpec, SandboxAuthorization, SandboxPolicy
from aegis.core.sandbox_launcher import SandboxLaunchPlan, SandboxLaunchProfile
from aegis.core.sandbox_runtime import (
    RuntimeAck,
    RuntimeCollection,
    RuntimeHandle,
    RuntimeInput,
    RuntimeInspection,
    RuntimeLease,
    RuntimeOwnership,
    RuntimePoll,
    RuntimeReadiness,
    RuntimeSupervisionResult,
    RuntimeSupervisorConfig,
    RuntimeTaskBudget,
    SandboxRuntimeTransport,
)
from aegis.sandbox.planning import SandboxPlanner


def _reply[T: Contract](kind: type[T], value: object) -> T:
    try:
        return validate_contract(kind, value)
    except InvalidInputError:
        raise VerificationFailedError() from None


@dataclass
class _Record:
    lease: RuntimeLease | None = None
    state: Literal["ACTIVE", "CLEANED", "QUARANTINED"] = "ACTIVE"


@dataclass
class _Run:
    spec: ExecutionSpec
    principal: Principal
    plan: SandboxLaunchPlan
    record: _Record
    attempted_create: bool = False
    handle: RuntimeHandle | None = None
    stdout: bytearray = field(default_factory=bytearray)
    stderr: bytearray = field(default_factory=bytearray)
    truncated: bool = False
    exit_code: int | None = None
    artifacts: tuple[ExecutionArtifact, ...] = ()


class SandboxSupervisor:
    """Single-loop bounded ledger, no replay/eviction of completed execution IDs.

    Quarantine retains capacity and the ownership lease for external reconciliation.
    The ledger is in memory, not durable recovery or a production audit store.
    Injected ports must cooperate with cancellation; asyncio cannot preempt host code.
    """

    def __init__(
        self,
        transport: SandboxRuntimeTransport,
        *,
        profile: SandboxLaunchProfile,
        policy: SandboxPolicy,
        resolver: MCPDataResolver | None = None,
        config: RuntimeSupervisorConfig | None = None,
    ) -> None:
        self._transport = transport
        self._profile = validate_contract(SandboxLaunchProfile, profile)
        self._policy = policy
        self._planner = SandboxPlanner(self._profile, policy=policy)
        self._resolver = resolver
        self._config = validate_contract(
            RuntimeSupervisorConfig, config or RuntimeSupervisorConfig()
        )
        self._records: dict[tuple[str, str], _Record] = {}
        self._events: deque[tuple[str, str]] = deque(maxlen=self._config.max_events)

    @property
    def active_runs(self) -> int:
        return sum(r.state == "ACTIVE" for r in self._records.values())

    @property
    def quarantined_runs(self) -> int:
        return sum(r.state == "QUARANTINED" for r in self._records.values())

    @property
    def occupied_slots(self) -> int:
        return self.active_runs + self.quarantined_runs

    @property
    def events(self) -> tuple[tuple[str, str], ...]:
        return tuple(self._events)

    def _fence(self, run: _Run) -> None:
        stamp = validate_contract(
            SandboxAuthorization, self._policy.authorize(run.spec, run.principal)
        )
        if stamp != run.plan.authorization:
            raise ForbiddenError()

    def _phase(self, run: _Run, phase: str) -> None:
        self._fence(run)
        self._events.append((run.spec.execution_id, phase))

    def _handle(self, run: _Run, value: RuntimeHandle) -> RuntimeHandle:
        handle = _reply(RuntimeHandle, value)
        if handle.lease != run.record.lease or (run.handle is not None and handle != run.handle):
            raise VerificationFailedError()
        return handle

    def _lease(self, run: _Run) -> RuntimeLease:
        if run.record.lease is None:
            raise VerificationFailedError()
        return run.record.lease

    async def _inputs(self, run: _Run) -> tuple[MCPResolvedData, ...]:
        data: list[MCPResolvedData] = []
        for ref in run.plan.input_refs:
            self._fence(run)
            assert self._resolver is not None
            resolved = _reply(
                MCPResolvedData,
                await self._resolver.resolve_data(
                    ref, run.principal, timeout_seconds=run.spec.limits.timeout_seconds
                ),
            ).model_copy(deep=True)
            self._fence(run)
            payload = canonical_json(resolved.data).encode("utf-8")
            if (
                resolved.reference != ref
                or len(payload) != ref.size_bytes
                or sha256(payload).hexdigest() != ref.checksum
            ):
                raise VerificationFailedError()
            data.append(resolved)
        return tuple(data)

    async def run(
        self,
        spec: ExecutionSpec,
        approved_input_refs: tuple[MCPDataRef, ...],
        principal: Principal,
        *,
        budget: RuntimeTaskBudget,
    ) -> RuntimeSupervisionResult:
        loop = asyncio.get_running_loop()
        started = loop.time()
        budget = validate_contract(RuntimeTaskBudget, budget)
        spec = validate_contract(ExecutionSpec, spec)
        principal = validate_contract(Principal, principal)
        plan = self._planner.plan(spec, approved_input_refs, principal)
        if plan.input_refs and self._resolver is None:
            raise InvalidInputError()
        reserve = (
            spec.limits.timeout_seconds
            + self._profile.kill_grace_seconds
            + self._profile.cleanup_timeout_seconds
        )
        key = (spec.tenant_id, spec.execution_id)
        if key in self._records:
            raise InvalidInputError()
        if (
            budget.remaining_seconds < reserve
            or self.occupied_slots >= self._config.max_concurrent_runs
            or len(self._records) >= self._config.max_records
        ):
            raise BudgetExceededError()
        record = _Record()
        self._records[key] = record
        run = _Run(spec, principal, plan, record)
        deadline = started + spec.limits.timeout_seconds
        outer_deadline = started + budget.remaining_seconds
        error: ErrorCode | None = None
        fatal: BaseException | None = None
        try:
            async with asyncio.timeout_at(deadline):
                await self._execute(run)
                if loop.time() >= deadline:
                    raise TimeoutError()
        except asyncio.CancelledError as exc:
            fatal = exc
        except TimeoutError:
            error = ErrorCode.TIMEOUT
        except AegisError as exc:
            error = exc.code
        except Exception:
            error = ErrorCode.INTERNAL_ERROR
        except BaseException as exc:
            fatal = exc

        # Shield cleanup from repeated caller cancellation, while the cleanup task
        # has its own absolute bound. No detached cleanup continues after return.
        cleanup = asyncio.create_task(self._cleanup(run, outer_deadline))
        while True:
            try:
                clean = await asyncio.shield(cleanup)
                break
            except asyncio.CancelledError as exc:
                fatal = exc
                if cleanup.done():
                    clean = False if cleanup.cancelled() else cleanup.result()
                    break
        if fatal is not None:
            record.state = "CLEANED" if clean else "QUARANTINED"
            self._events.append((spec.execution_id, record.state))
            self._events.append(
                (
                    spec.execution_id,
                    "CANCELLED" if isinstance(fatal, asyncio.CancelledError) else "ABORTED",
                )
            )
            raise fatal
        if clean and error is None:
            try:
                # Cleanup is another await. A saved candidate cannot escape a
                # revocation or the original deadline during cleanup/publication.
                async with asyncio.timeout_at(deadline):
                    self._fence(run)
                    await self._inputs(run)
                    self._fence(run)
                    if loop.time() >= deadline:
                        raise TimeoutError()
            except asyncio.CancelledError:
                record.state = "CLEANED"
                self._events.append((spec.execution_id, record.state))
                self._events.append((spec.execution_id, "CANCELLED"))
                raise
            except TimeoutError:
                error = ErrorCode.TIMEOUT
            except AegisError as exc:
                error = exc.code
            except Exception:
                error = ErrorCode.INTERNAL_ERROR
        record.state = "CLEANED" if clean else "QUARANTINED"
        self._events.append((spec.execution_id, record.state))
        status: Literal["SUCCEEDED", "FAILED", "TIMED_OUT", "QUARANTINED"]
        if not clean:
            status = "QUARANTINED"
            error = error or ErrorCode.INTERNAL_ERROR
        else:
            status = (
                "SUCCEEDED"
                if error is None
                else "TIMED_OUT"
                if error == ErrorCode.TIMEOUT
                else "FAILED"
            )
        return RuntimeSupervisionResult(
            plan_checksum=plan.checksum,
            status=status,
            error_code=error,
            cleanup_confirmed=clean,
            exit_code=run.exit_code,
            stdout=run.stdout.decode("utf-8", errors="ignore") if error is None else "",
            stderr=run.stderr.decode("utf-8", errors="ignore") if error is None else "",
            output_truncated=run.truncated,
            artifacts=run.artifacts if error is None else (),
        )

    async def _execute(self, run: _Run) -> None:
        self._phase(run, "PREFLIGHT")
        ready = _reply(RuntimeReadiness, await self._transport.preflight(run.plan))
        self._fence(run)
        if ready.profile_checksum != run.plan.profile_checksum:
            raise VerificationFailedError()
        lease = RuntimeLease(
            runtime_instance_id=ready.runtime_instance_id,
            lease_id=uuid4().hex,
            ownership_token=uuid4().hex,
            plan_checksum=run.plan.checksum,
        )
        if any(
            r.lease is not None and r.lease.lease_id == lease.lease_id
            for r in self._records.values()
        ):
            raise VerificationFailedError()
        run.record.lease = lease
        await self._inputs(run)  # deny source access before creating a resource
        self._phase(run, "CREATE")
        run.attempted_create = True  # before await: disconnect/cancel can be ambiguous
        run.handle = self._handle(run, await self._transport.create(lease, run.plan))
        self._phase(run, "INSPECT")
        inspection = _reply(RuntimeInspection, await self._transport.inspect(run.handle))
        self._fence(run)
        self._handle(run, inspection.handle)
        if (
            inspection.state != "CREATED"
            or inspection.profile_checksum != ready.profile_checksum
            or inspection.image_digest != ready.image_digest
            or inspection.runtime_instance_id != ready.runtime_instance_id
        ):
            raise VerificationFailedError()
        inputs = await self._inputs(run)
        self._phase(run, "STAGE")
        staged = _reply(
            RuntimeAck,
            await self._transport.stage(
                run.handle, RuntimeInput(code=run.spec.code, inputs=inputs)
            ),
        )
        self._handle(run, staged.handle)
        self._fence(run)
        await self._inputs(run)  # staged bytes do not retain authority to start
        self._phase(run, "START")
        self._handle(run, _reply(RuntimeAck, await self._transport.start(run.handle)).handle)
        self._fence(run)
        previous = (0.0, 0, 0)
        for sequence in range(1, self._config.max_polls + 1):
            self._phase(run, "POLL")
            poll = _reply(RuntimePoll, await self._transport.poll(run.handle))
            self._handle(run, poll.handle)
            self._fence(run)
            if poll.sequence != sequence:
                raise VerificationFailedError()
            current = (poll.cpu_seconds, poll.peak_memory_bytes, poll.peak_processes)
            if any(now < before for now, before in zip(current, previous, strict=True)):
                raise VerificationFailedError()
            previous = current
            for buffer, text, cap in (
                (run.stdout, poll.stdout, run.spec.limits.max_stdout_bytes),
                (run.stderr, poll.stderr, run.spec.limits.max_stderr_bytes),
            ):
                encoded = text.encode("utf-8")
                available = cap - len(buffer)
                buffer.extend(encoded[:available])
                run.truncated |= len(encoded) > available
            if (
                run.truncated
                or poll.cpu_seconds > run.spec.limits.cpu_seconds
                or poll.peak_memory_bytes > run.spec.limits.memory_bytes
                or poll.peak_processes > run.spec.limits.max_processes
            ):
                raise BudgetExceededError()
            if poll.state == "EXITED":
                run.exit_code = poll.exit_code
                if poll.exit_code != 0:
                    raise AegisError()
                break
            await asyncio.sleep(self._config.poll_interval_seconds)
        else:
            raise BudgetExceededError()
        self._phase(run, "COLLECT")
        collection = _reply(RuntimeCollection, await self._transport.collect(run.handle))
        self._handle(run, collection.handle)
        self._fence(run)
        artifacts = collection.artifacts
        if (
            len({a.id for a in artifacts}) != len(artifacts)
            or len({a.path_ref.casefold() for a in artifacts}) != len(artifacts)
            or any(
                a.tenant_id != run.spec.tenant_id or a.task_id != run.spec.task_id
                for a in artifacts
            )
        ):
            raise VerificationFailedError()
        limits = run.spec.limits
        if (
            len(artifacts) > limits.max_artifacts
            or any(a.size_bytes > limits.max_artifact_bytes for a in artifacts)
            or sum(a.size_bytes for a in artifacts) > limits.max_total_artifact_bytes
        ):
            raise BudgetExceededError()
        await self._inputs(run)
        self._fence(run)
        run.artifacts = artifacts

    async def _owned(self, run: _Run) -> RuntimeOwnership:
        owner = _reply(RuntimeOwnership, await self._transport.reconcile(self._lease(run)))
        if owner.lease != run.record.lease:
            raise VerificationFailedError()
        if owner.handle is not None:
            run.handle = self._handle(run, owner.handle)
        return owner

    async def _cleanup(self, run: _Run, outer_deadline: float) -> bool:
        if not run.attempted_create:
            return True
        loop = asyncio.get_running_loop()
        deadline = min(
            outer_deadline,
            loop.time() + self._profile.kill_grace_seconds + self._profile.cleanup_timeout_seconds,
        )
        try:
            async with asyncio.timeout_at(deadline):
                owner = await self._owned(run)
                if owner.state == "ABSENT":
                    return owner.no_descendants and owner.creation_settled
                if owner.state == "UNKNOWN" or owner.handle is None:
                    return False
                handle = owner.handle
                if owner.state == "RUNNING" or not owner.no_descendants:
                    grace = min(deadline, loop.time() + self._profile.kill_grace_seconds)
                    try:
                        async with asyncio.timeout_at(grace):
                            self._handle(
                                run,
                                _reply(
                                    RuntimeAck, await self._transport.signal(handle, "TERM")
                                ).handle,
                            )
                            for _ in range(self._config.max_polls):
                                owner = await self._owned(run)
                                if owner.state != "RUNNING" and owner.no_descendants:
                                    break
                                await asyncio.sleep(self._config.poll_interval_seconds)
                    except Exception:
                        pass  # TERM acknowledgement/failure is never proof of exit
                    if owner.state == "RUNNING" or not owner.no_descendants:
                        self._handle(
                            run,
                            _reply(RuntimeAck, await self._transport.signal(handle, "KILL")).handle,
                        )
                        for _ in range(self._config.max_polls):
                            owner = await self._owned(run)
                            if owner.state != "RUNNING" and owner.no_descendants:
                                break
                            await asyncio.sleep(self._config.poll_interval_seconds)
                if owner.state == "ABSENT":
                    return owner.no_descendants and owner.creation_settled
                if owner.state not in {"CREATED", "STOPPED"} or not owner.no_descendants:
                    return False
                self._handle(run, _reply(RuntimeAck, await self._transport.remove(handle)).handle)
                final = await self._owned(run)
                return final.state == "ABSENT" and final.no_descendants and final.creation_settled
        except (Exception, asyncio.CancelledError):
            return False
