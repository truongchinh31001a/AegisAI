"""Bounded ephemeral task metadata; atomic local CAS, no durable worker ownership."""

from threading import RLock

from pydantic import ValidationError

from aegis.core.contracts import TaskState, validate_contract
from aegis.core.errors import BudgetExceededError, InvalidInputError, VerificationFailedError
from aegis.core.json import canonical_json
from aegis.core.task_lifecycle import LifecycleLimits, TaskKey, TaskRecord


def checked_task_record(value: object) -> TaskRecord:
    try:
        return TaskRecord.model_validate(value).model_copy(deep=True)
    except (ValidationError, ValueError, TypeError, UnicodeError, RecursionError):
        raise VerificationFailedError() from None


class InMemoryTaskRepository:
    def __init__(self, limits: LifecycleLimits | None = None) -> None:
        self._limits = validate_contract(
            LifecycleLimits, limits if limits is not None else LifecycleLimits()
        )
        self._records: dict[TaskKey, TaskRecord] = {}
        self._lock = RLock()

    @property
    def limits(self) -> LifecycleLimits:
        return self._limits

    def _bounded(self, record: TaskRecord) -> None:
        if (
            len(canonical_json(record.manifest.model_dump(mode="json")))
            > self.limits.max_manifest_chars
            or len(record.events) > self.limits.max_events
            or record.state in {TaskState.QUEUED, TaskState.RUNNING, TaskState.VERIFYING}
            and len(record.events) >= self.limits.max_events
            or record.result is not None
            and len(canonical_json(record.result)) > self.limits.max_candidate_chars
        ):
            raise BudgetExceededError()

    async def create(self, record: TaskRecord) -> TaskRecord:
        record = checked_task_record(record)
        self._bounded(record)
        if record.revision != 0:
            raise InvalidInputError()
        with self._lock:
            if record.key in self._records:
                raise InvalidInputError()
            if len(self._records) >= self.limits.max_records:
                raise BudgetExceededError()
            self._records[record.key] = record
            return record.model_copy(deep=True)

    async def load(self, key: TaskKey) -> TaskRecord | None:
        key = validate_contract(TaskKey, key)
        with self._lock:
            record = self._records.get(key)
            if record is None:
                return None
            result = checked_task_record(record)
            if result.key != key:
                raise VerificationFailedError()
            return result

    async def compare_and_swap(self, record: TaskRecord, *, expected_revision: int) -> TaskRecord:
        record = checked_task_record(record)
        self._bounded(record)
        if type(expected_revision) is not int or not 0 <= expected_revision <= 63:
            raise InvalidInputError()
        with self._lock:
            old = self._records.get(record.key)
            if old is None:
                raise InvalidInputError()
            old = checked_task_record(old)
            if old.revision != expected_revision:
                raise InvalidInputError()
            if (
                record.revision != old.revision + 1
                or record.manifest != old.manifest
                or record.manifest_hash != old.manifest_hash
                or record.events[:-1] != old.events
            ):
                raise VerificationFailedError()
            self._records[record.key] = record
            return record.model_copy(deep=True)
