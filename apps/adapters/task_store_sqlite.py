"""Pinned local durable task metadata reference; no worker lease or action replay."""

import os
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from uuid import uuid4

from aegis.core.contracts import validate_contract
from aegis.core.errors import (
    BudgetExceededError,
    InvalidInputError,
    ProviderUnavailableError,
    VerificationFailedError,
)
from aegis.core.json import canonical_json, parse_json
from aegis.core.task_lifecycle import LifecycleLimits, TaskKey, TaskRecord, lifecycle_digest
from aegis.harness.task_store import check_task_bounds, check_task_update, checked_task_record

_META = (
    "CREATE TABLE task_meta (id INTEGER PRIMARY KEY CHECK(id=1), "
    "version TEXT NOT NULL, store_id TEXT NOT NULL, limits_json TEXT NOT NULL)"
)
_RECORDS = (
    "CREATE TABLE task_records (tenant_id TEXT NOT NULL, user_id TEXT NOT NULL, "
    "task_id TEXT NOT NULL, revision INTEGER NOT NULL CHECK(revision BETWEEN 0 AND 63), "
    "payload TEXT NOT NULL, checksum TEXT NOT NULL, PRIMARY KEY(tenant_id,user_id,task_id))"
)
_VERSION = "local-task-repository-v1"


class SQLiteTaskRepository:
    """Each operation owns one short, bounded-wait local writer transaction.

    Provision explicitly with create=True; reopen with the trusted store ID and
    identical limits. No automatic creation, repair, migration, retry or eviction.
    Storage uncertainty retires this instance; reopen explicitly and inspect facts.
    """

    def __init__(
        self,
        path: Path,
        *,
        limits: LifecycleLimits | None = None,
        create: bool = False,
        expected_store_id: str | None = None,
        wait_ms: int = 100,
    ) -> None:
        if (
            not isinstance(path, Path)
            or type(create) is not bool
            or create == (expected_store_id is not None)
            or type(wait_ms) is not int
            or not 0 <= wait_ms <= 1000
        ):
            raise InvalidInputError()
        self._limits = validate_contract(
            LifecycleLimits, limits if limits is not None else LifecycleLimits()
        )
        self._store_id = uuid4().hex if create else expected_store_id
        # Store IDs are opaque provisioning identities, never caller-discovered authority.
        if (
            not isinstance(self._store_id, str)
            or len(self._store_id) != 32
            or any(c not in "0123456789abcdef" for c in self._store_id)
        ):
            raise InvalidInputError()
        self._limits_json = canonical_json(self.limits.model_dump(mode="json"))
        self._wait_ms, self._pid, self._closed = wait_ms, os.getpid(), False
        self._payload_cap = (
            6 * (self.limits.max_manifest_chars + self.limits.max_candidate_chars) + 65536
        )
        try:
            self._path = path.resolve()
            if create:
                with self._path.open("xb"):
                    pass
            stat = self._path.stat()
            self._identity = stat.st_dev, stat.st_ino
            with self._transaction(provision=create) as connection:
                if create:
                    connection.execute(_META)
                    connection.execute(_RECORDS)
                    connection.execute(
                        "INSERT INTO task_meta VALUES(1,?,?,?)",
                        (_VERSION, self.store_id, self._limits_json),
                    )
                if connection.execute("PRAGMA quick_check").fetchall() != [("ok",)]:
                    raise VerificationFailedError()
                self._read_all(connection)
        except OSError:
            self._closed = True
            raise ProviderUnavailableError() from None

    @property
    def limits(self) -> LifecycleLimits:
        return self._limits

    @property
    def store_id(self) -> str:
        assert self._store_id is not None
        return self._store_id

    def close(self) -> None:
        self._closed = True

    def _check_file(self) -> None:
        stat = self._path.stat()
        if (stat.st_dev, stat.st_ino) != self._identity:
            self._closed = True
            raise VerificationFailedError()

    def _commit(self, connection: sqlite3.Connection) -> None:
        connection.execute("COMMIT")

    @contextmanager
    def _transaction(self, *, provision: bool = False) -> Iterator[sqlite3.Connection]:
        if self._closed or self._pid != os.getpid():
            raise ProviderUnavailableError()
        connection: sqlite3.Connection | None = None
        try:
            self._check_file()
            connection = sqlite3.connect(
                self._path.as_uri() + "?mode=rw",
                uri=True,
                isolation_level=None,
                timeout=self._wait_ms / 1000,
            )
            connection.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, self._payload_cap * 4 + 4096)
            if provision:
                connection.execute("PRAGMA journal_mode=DELETE")
            connection.execute("PRAGMA synchronous=EXTRA")
            if connection.execute("PRAGMA journal_mode").fetchone() != (
                "delete",
            ) or connection.execute("PRAGMA synchronous").fetchone() != (3,):
                self._closed = True
                raise VerificationFailedError()
            connection.execute("BEGIN IMMEDIATE")
            self._check_file()
            yield connection
            self._check_file()
            self._commit(connection)
        except (sqlite3.Error, OSError):
            self._closed = True
            raise ProviderUnavailableError() from None
        finally:
            if connection is not None:
                # Closing rolls back only transactions still open. A lost COMMIT
                # acknowledgement may already be durable; never replay the write.
                try:
                    connection.close()
                except sqlite3.Error:
                    self._closed = True
                    raise ProviderUnavailableError() from None

    def _read_all(self, connection: sqlite3.Connection) -> dict[TaskKey, TaskRecord]:
        try:
            return self._validated_records(connection)
        except VerificationFailedError:
            self._closed = True
            raise

    def _validated_records(self, connection: sqlite3.Connection) -> dict[TaskKey, TaskRecord]:
        schema = connection.execute(
            "SELECT name,sql FROM sqlite_master WHERE sql IS NOT NULL ORDER BY name LIMIT 3"
        ).fetchall()
        if schema != [("task_meta", _META), ("task_records", _RECORDS)]:
            raise VerificationFailedError()
        if connection.execute("SELECT * FROM task_meta LIMIT 2").fetchall() != [
            (1, _VERSION, self.store_id, self._limits_json)
        ]:
            raise VerificationFailedError()
        rows = connection.execute(
            "SELECT tenant_id,user_id,task_id,revision,checksum,"
            "CASE WHEN length(payload)<=? THEN payload ELSE NULL END "
            "FROM task_records LIMIT ?",
            (self._payload_cap, self.limits.max_records + 1),
        ).fetchall()
        if len(rows) > self.limits.max_records:
            raise VerificationFailedError()
        records: dict[TaskKey, TaskRecord] = {}
        for tenant, user, task, revision, checksum, payload in rows:
            try:
                if not isinstance(payload, str):
                    raise ValueError()
                record = checked_task_record(parse_json(payload))
                check_task_bounds(record, self.limits)
                if (
                    (tenant, user, task) != tuple(record.key.model_dump().values())
                    or type(revision) is not int
                    or revision != record.revision
                    or checksum != lifecycle_digest(record)
                    or payload != canonical_json(record.model_dump(mode="json"))
                ):
                    raise ValueError()
            except (ValueError, TypeError, RecursionError, BudgetExceededError):
                raise VerificationFailedError() from None
            records[record.key] = record
        return records

    def _payload(self, record: TaskRecord) -> str:
        try:
            payload = canonical_json(record.model_dump(mode="json"))
            payload.encode("utf-8")
            if len(payload) > self._payload_cap:
                raise ValueError()
            return payload
        except (ValueError, TypeError, UnicodeError, RecursionError):
            raise VerificationFailedError() from None

    async def create(self, record: TaskRecord) -> TaskRecord:
        record = checked_task_record(record)
        check_task_bounds(record, self.limits)
        if record.revision != 0:
            raise InvalidInputError()
        payload = self._payload(record)
        with self._transaction() as connection:
            records = self._read_all(connection)
            if record.key in records:
                raise InvalidInputError()
            if len(records) >= self.limits.max_records:
                raise BudgetExceededError()
            connection.execute(
                "INSERT INTO task_records VALUES(?,?,?,?,?,?)",
                (*record.key.model_dump().values(), 0, payload, lifecycle_digest(record)),
            )
        return record.model_copy(deep=True)

    async def load(self, key: TaskKey) -> TaskRecord | None:
        key = validate_contract(TaskKey, key)
        with self._transaction() as connection:
            record = self._read_all(connection).get(key)
        return record

    async def compare_and_swap(self, record: TaskRecord, *, expected_revision: int) -> TaskRecord:
        record = checked_task_record(record)
        check_task_bounds(record, self.limits)
        if type(expected_revision) is not int or not 0 <= expected_revision <= 63:
            raise InvalidInputError()
        payload = self._payload(record)
        with self._transaction() as connection:
            old = self._read_all(connection).get(record.key)
            if old is None:
                raise InvalidInputError()
            check_task_update(old, record, expected_revision)
            changed = connection.execute(
                "UPDATE task_records SET revision=?,payload=?,checksum=? "
                "WHERE tenant_id=? AND user_id=? AND task_id=? AND revision=?",
                (
                    record.revision,
                    payload,
                    lifecycle_digest(record),
                    *record.key.model_dump().values(),
                    expected_revision,
                ),
            ).rowcount
            if changed != 1:
                raise VerificationFailedError()
        return record.model_copy(deep=True)
