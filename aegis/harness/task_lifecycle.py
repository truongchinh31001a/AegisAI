"""Authorized metadata lifecycle; no model/tool execution, retry, lease or recovery."""

import asyncio
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager

from pydantic import JsonValue, ValidationError

from aegis.core.contracts import Principal, TaskState, validate_contract
from aegis.core.errors import (
    AegisError,
    BudgetExceededError,
    ErrorCode,
    ForbiddenError,
    InvalidInputError,
    OperationTimeoutError,
    ProviderUnavailableError,
    VerificationFailedError,
)
from aegis.core.json import canonical_json, parse_json
from aegis.core.task_lifecycle import (
    LifecycleCandidate,
    LifecycleCommand,
    LifecycleEvent,
    LifecycleEventKind,
    LifecycleLimits,
    LifecycleOperation,
    LifecycleVerification,
    TaskCompletionVerifier,
    TaskKey,
    TaskLifecyclePolicy,
    TaskManifest,
    TaskRecord,
    TaskRepository,
    lifecycle_digest,
    lifecycle_principal_hash,
    lifecycle_target,
)
from aegis.harness.task_store import checked_task_record


def _cancelled() -> None:
    task = asyncio.current_task()
    if task is not None and task.cancelling():
        raise asyncio.CancelledError()


class TaskLifecycle:
    def __init__(
        self,
        repository: TaskRepository,
        policy: TaskLifecyclePolicy,
        verifier: TaskCompletionVerifier,
    ) -> None:
        self._repository, self._policy, self._verifier = repository, policy, verifier
        self._limits = validate_contract(LifecycleLimits, repository.limits)

    @asynccontextmanager
    async def _operation(self) -> AsyncIterator[Callable[[], None]]:
        _cancelled()
        loop = asyncio.get_running_loop()
        deadline = loop.time() + self._limits.operation_timeout_seconds

        def ready() -> None:
            _cancelled()
            if loop.time() >= deadline:
                raise OperationTimeoutError()

        try:
            async with asyncio.timeout(self._limits.operation_timeout_seconds):
                yield ready
        except TimeoutError:
            raise OperationTimeoutError() from None
        except AegisError:
            raise
        except Exception:
            raise ProviderUnavailableError() from None
        finally:
            _cancelled()

    def _identity(self, task_id: str, principal: Principal) -> tuple[TaskKey, Principal]:
        principal = validate_contract(Principal, principal)
        key = validate_contract(
            TaskKey,
            {"tenant_id": principal.tenant_id, "user_id": principal.user_id, "task_id": task_id},
        )
        return key, principal

    def _authorize(self, operation: LifecycleOperation, key: TaskKey, principal: Principal) -> None:
        try:
            self._policy.authorize(operation, key, principal)
        finally:
            _cancelled()

    def _source_check(self, record: TaskRecord, principal: Principal) -> None:
        if record.verification is not None:
            try:
                self._verifier.check(
                    record.verification.model_copy(deep=True),
                    record.manifest.model_copy(deep=True),
                    principal,
                )
            finally:
                _cancelled()

    async def _load(
        self,
        operation: LifecycleOperation,
        key: TaskKey,
        principal: Principal,
        ready: Callable[[], None],
    ) -> TaskRecord:
        self._authorize(operation, key, principal)
        raw = await self._repository.load(key)
        ready()
        if raw is None:
            raise InvalidInputError()
        record = checked_task_record(raw)
        if record.key != key:
            raise VerificationFailedError()
        self._authorize(operation, key, principal)
        ready()
        return record

    def _publish(
        self,
        operation: LifecycleOperation,
        record: TaskRecord,
        principal: Principal,
        ready: Callable[[], None],
    ) -> TaskRecord:
        self._source_check(record, principal)
        self._authorize(operation, record.key, principal)
        response = record.model_copy(deep=True)
        ready()
        return response

    @staticmethod
    def _event(
        kind: LifecycleEventKind,
        principal: Principal,
        current: TaskRecord | None = None,
        error_code: ErrorCode | None = None,
    ) -> LifecycleEvent:
        previous = current.state if current else None
        if kind == "BUDGET_EXCEEDED":
            error_code = ErrorCode.BUDGET_EXCEEDED
        if kind == "VERIFICATION_FAILED":
            error_code = ErrorCode.VERIFICATION_FAILED
        try:
            target = lifecycle_target(previous, kind)
        except ValueError:
            raise InvalidInputError() from None
        return LifecycleEvent(
            sequence=len(current.events) + 1 if current else 1,
            previous=previous,
            state=target,
            kind=kind,
            actor_hash=lifecycle_principal_hash(principal),
            error_code=error_code,
        )

    def _next(
        self,
        old: TaskRecord,
        event: LifecycleEvent,
        proof: LifecycleVerification | None = None,
        result: dict[str, JsonValue] | None = None,
    ) -> TaskRecord:
        if (
            len(old.events) >= self._limits.max_events
            or event.state in {TaskState.QUEUED, TaskState.RUNNING, TaskState.VERIFYING}
            and len(old.events) + 1 >= self._limits.max_events
        ):
            raise BudgetExceededError()
        return checked_task_record(
            old.model_dump()
            | {
                "revision": old.revision + 1,
                "events": (*old.events, event),
                "state": event.state,
                "verification": proof,
                "result": result,
            }
        )

    async def _commit(
        self,
        operation: LifecycleOperation,
        old: TaskRecord,
        updated: TaskRecord,
        principal: Principal,
        ready: Callable[[], None],
    ) -> TaskRecord:
        self._authorize(operation, old.key, principal)
        self._source_check(updated, principal)
        ready()
        raw = await self._repository.compare_and_swap(
            updated.model_copy(deep=True), expected_revision=old.revision
        )
        ready()
        saved = checked_task_record(raw)
        if saved != updated:
            raise VerificationFailedError()
        return self._publish(operation, saved, principal, ready)

    async def submit(self, manifest: TaskManifest, principal: Principal) -> TaskRecord:
        manifest = validate_contract(TaskManifest, manifest).model_copy(deep=True)
        key, principal = self._identity(manifest.task.task_id, principal)
        if (key.tenant_id, key.user_id) != (manifest.task.tenant_id, manifest.task.user_id):
            raise ForbiddenError()
        try:
            text = canonical_json(manifest.model_dump(mode="json"))
            text.encode()
        except (ValueError, TypeError, UnicodeError, RecursionError):
            raise InvalidInputError() from None
        if len(text) > self._limits.max_manifest_chars:
            raise BudgetExceededError()
        async with self._operation() as ready:
            self._authorize("submit", key, principal)
            record = TaskRecord(
                key=key,
                manifest=manifest,
                manifest_hash=lifecycle_digest(manifest),
                revision=0,
                state=TaskState.QUEUED,
                events=(self._event("SUBMITTED", principal),),
            )
            ready()
            raw = await self._repository.create(record.model_copy(deep=True))
            ready()
            saved = checked_task_record(raw)
            if saved != record:
                raise VerificationFailedError()
            return self._publish("submit", saved, principal, ready)

    async def read(self, task_id: str, principal: Principal) -> TaskRecord:
        key, principal = self._identity(task_id, principal)
        async with self._operation() as ready:
            record = await self._load("read", key, principal, ready)
            if record.result is not None:
                # A saved success is not authority to republish its data.
                raw = await self._verifier.verify(
                    record.manifest.model_copy(deep=True),
                    record.model_copy(deep=True).result or {},
                    principal,
                )
                ready()
                try:
                    fresh = LifecycleVerification.model_validate(raw)
                except ValidationError:
                    raise VerificationFailedError() from None
                if fresh != record.verification:
                    raise VerificationFailedError()
            return self._publish("read", record, principal, ready)

    async def advance(
        self,
        task_id: str,
        command: LifecycleCommand,
        principal: Principal,
    ) -> TaskRecord:
        key, principal = self._identity(task_id, principal)
        command = validate_contract(LifecycleCommand, command)
        operation: LifecycleOperation = "cancel" if command.kind == "CANCELLED" else "advance"
        async with self._operation() as ready:
            old = await self._load(operation, key, principal, ready)
            if old.revision != command.expected_revision:
                raise InvalidInputError()
            event = self._event(command.kind, principal, old, command.error_code)
            updated = self._next(old, event)
            return await self._commit(operation, old, updated, principal, ready)

    async def complete(
        self,
        task_id: str,
        expected_revision: int,
        candidate: dict[str, JsonValue],
        principal: Principal,
    ) -> TaskRecord:
        key, principal = self._identity(task_id, principal)
        # Reuse strict revision validation; completion is never a generic command.
        validate_contract(
            LifecycleCommand, {"expected_revision": expected_revision, "kind": "VERIFYING"}
        )
        checked = validate_contract(LifecycleCandidate, {"data": candidate}).model_copy(deep=True)
        try:
            text = canonical_json(checked.data)
            text.encode()
        except (ValueError, TypeError, UnicodeError, RecursionError):
            raise InvalidInputError() from None
        if len(text) > self._limits.max_candidate_chars:
            raise BudgetExceededError()
        # Parse a detached canonical snapshot before the verifier await.
        data = validate_contract(LifecycleCandidate, {"data": parse_json(text)}).data
        async with self._operation() as ready:
            old = await self._load("complete", key, principal, ready)
            if old.revision != expected_revision or old.state != TaskState.VERIFYING:
                raise InvalidInputError()
            raw = await self._verifier.verify(
                old.manifest.model_copy(deep=True), checked.model_copy(deep=True).data, principal
            )
            ready()
            try:
                proof = LifecycleVerification.model_validate(raw)
            except ValidationError:
                raise VerificationFailedError() from None
            if (
                proof.manifest_hash != old.manifest_hash
                or proof.candidate_hash != lifecycle_digest(data)
                or proof.principal_hash != lifecycle_principal_hash(principal)
                or proof.verifier_version != old.manifest.verifier_version
            ):
                raise VerificationFailedError()
            kinds: dict[str, LifecycleEventKind] = {
                "PASSED": "VERIFIED",
                "INCOMPLETE": "INCOMPLETE",
                "FAILED": "VERIFICATION_FAILED",
            }
            kind = kinds[proof.verdict]
            event = self._event(kind, principal, old)
            updated = self._next(old, event, proof, data if proof.verdict == "PASSED" else None)
            return await self._commit("complete", old, updated, principal, ready)
