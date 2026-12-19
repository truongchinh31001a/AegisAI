"""Pinned local interprocess bootstrap mutex; synthetic metadata only, no TTL lease."""

import os
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from uuid import uuid4

from aegis.core.contracts import validate_contract
from aegis.core.errors import (
    AegisError,
    InvalidInputError,
    ProviderUnavailableError,
    VerificationFailedError,
)
from aegis.core.sandbox_bridge import JournalSession


class SQLiteBootstrapCoordinator:
    """Hold one SQLite writer transaction across B -> A -> B bootstrap.

    All cooperating processes must use this same retained local file and pins.
    No TTL, lease theft, distributed lock or cross-store atomicity is supplied.
    Each thread/process opens its own handle; forked/inherited handles are refused.
    """

    def __init__(
        self,
        path: Path,
        *,
        backend_id: str,
        journal_store_id: str,
        create: bool = False,
        expected_coordinator_id: str | None = None,
        wait_ms: int = 100,
    ) -> None:
        if (
            not isinstance(path, Path)
            or type(create) is not bool
            or (create and expected_coordinator_id is not None)
            or (not create and expected_coordinator_id is None)
            or type(wait_ms) is not int
            or not 0 <= wait_ms <= 1000
        ):
            raise InvalidInputError()
        for pin in (backend_id, journal_store_id):
            validate_contract(JournalSession, {"store_id": pin, "fence": 1})
        if expected_coordinator_id is not None:
            validate_contract(JournalSession, {"store_id": expected_coordinator_id, "fence": 1})
        self._backend_id, self._journal_id = backend_id, journal_store_id
        self._coordinator_id = uuid4().hex if create else expected_coordinator_id
        self._pid, self._held, self._poisoned = os.getpid(), False, False
        try:
            self._path = path.resolve()
            if create:
                with self._path.open("xb"):
                    pass
            self._connection = sqlite3.connect(
                self._path.as_uri() + "?mode=rw",
                uri=True,
                isolation_level=None,
                timeout=wait_ms / 1000,
            )
            self._connection.row_factory = sqlite3.Row
            stat = self._path.stat()
            self._file_identity = stat.st_dev, stat.st_ino
            if create:
                self._connection.execute("PRAGMA journal_mode=DELETE")
            self._connection.execute("PRAGMA synchronous=EXTRA")
            if (
                self._connection.execute("PRAGMA journal_mode").fetchone()[0] != "delete"
                or self._connection.execute("PRAGMA synchronous").fetchone()[0] != 3
            ):
                raise VerificationFailedError()
            if create:
                self._connection.execute("BEGIN IMMEDIATE")
                self._connection.execute(
                    "CREATE TABLE coordinator_meta (id INTEGER PRIMARY KEY CHECK(id=1), "
                    "version TEXT NOT NULL, coordinator_id TEXT NOT NULL, "
                    "backend_id TEXT NOT NULL, journal_id TEXT NOT NULL)"
                )
                self._connection.execute(
                    "INSERT INTO coordinator_meta VALUES(1,?,?,?,?)",
                    (
                        "synthetic-bootstrap-coordinator-v1",
                        self._coordinator_id,
                        backend_id,
                        journal_store_id,
                    ),
                )
                self._connection.execute("COMMIT")
            self._validate()
        except BaseException as error:
            if hasattr(self, "_connection"):
                self._connection.close()
            if isinstance(error, (sqlite3.Error, OSError)):
                raise ProviderUnavailableError() from None
            raise

    @property
    def coordinator_id(self) -> str:
        assert self._coordinator_id is not None
        return self._coordinator_id

    def bind(self, backend_id: str, journal_store_id: str) -> None:
        """Check application-owned pins before any bootstrap side effect."""
        if (backend_id, journal_store_id) != (self._backend_id, self._journal_id):
            raise VerificationFailedError()

    def _validate(self) -> None:
        stat = self._path.stat()
        if (stat.st_dev, stat.st_ino) != self._file_identity:
            raise VerificationFailedError()
        tables = self._connection.execute(
            "SELECT name FROM sqlite_master WHERE type='table' LIMIT 2"
        ).fetchall()
        if [r[0] for r in tables] != ["coordinator_meta"]:
            raise VerificationFailedError()
        if (
            self._connection.execute("PRAGMA journal_mode").fetchone()[0] != "delete"
            or self._connection.execute("PRAGMA synchronous").fetchone()[0] != 3
        ):
            raise VerificationFailedError()
        rows = self._connection.execute("SELECT * FROM coordinator_meta LIMIT 2").fetchall()
        if len(rows) != 1 or tuple(rows[0]) != (
            1,
            "synthetic-bootstrap-coordinator-v1",
            self._coordinator_id,
            self._backend_id,
            self._journal_id,
        ):
            raise VerificationFailedError()

    def _ready(self) -> None:
        if self._poisoned or os.getpid() != self._pid:
            raise ProviderUnavailableError()

    def check(self) -> None:
        """Require the same still-held writer transaction at each bootstrap boundary."""
        self._ready()
        try:
            if not self._held or not self._connection.in_transaction:
                raise VerificationFailedError()
            self._validate()
        except (sqlite3.Error, OSError):
            raise ProviderUnavailableError() from None

    def _release(self) -> None:
        try:
            if not self._connection.in_transaction:
                raise VerificationFailedError()
            self._connection.execute("ROLLBACK")
            if self._connection.in_transaction:
                raise VerificationFailedError()
        except (sqlite3.Error, AegisError):
            self._retire()
            raise ProviderUnavailableError() from None

    def _retire(self) -> None:
        self._poisoned = True
        try:
            self._connection.close()
        except sqlite3.Error:
            pass

    @contextmanager
    def hold(self) -> Iterator[None]:
        self._ready()
        if self._held:
            raise InvalidInputError()
        try:
            self._connection.execute("BEGIN IMMEDIATE")
        except sqlite3.Error:
            # A missing acquisition acknowledgement may still leave a held writer lock.
            try:
                if self._connection.in_transaction:
                    self._retire()
            except sqlite3.Error:
                self._retire()
            raise ProviderUnavailableError() from None
        self._held = True
        try:
            self.check()
            yield
            self.check()
        except BaseException:
            try:
                self._release()
            except AegisError:
                pass  # Preserve cancellation/original failure; handle remains retired.
            raise
        else:
            self._release()  # Failure here suppresses a would-be successful result.
        finally:
            self._held = False

    def close(self) -> None:
        if self._held:
            raise InvalidInputError()
        self._poisoned = True
        self._connection.close()
