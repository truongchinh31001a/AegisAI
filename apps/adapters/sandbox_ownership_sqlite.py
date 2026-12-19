"""Explicit-file SQLite ownership reference, not a production launcher database."""

import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from hashlib import sha256
from pathlib import Path
from uuid import uuid4

from aegis.core.contracts import validate_contract
from aegis.core.errors import (
    BudgetExceededError,
    ForbiddenError,
    InvalidInputError,
    ProviderUnavailableError,
    VerificationFailedError,
)
from aegis.core.json import canonical_json, parse_json
from aegis.core.sandbox_bridge import (
    JournalSession,
    OwnershipEvent,
    OwnershipRecord,
    OwnershipStoreConfig,
    validate_ownership_transition,
)

_SCHEMA = (
    "CREATE TABLE journal_meta (id INTEGER PRIMARY KEY CHECK(id=1), "
    "version TEXT NOT NULL, store_id TEXT NOT NULL, fence INTEGER NOT NULL, "
    "max_records INTEGER NOT NULL, max_events INTEGER NOT NULL)",
    "CREATE TABLE ownership (lease_id TEXT PRIMARY KEY, tenant_id TEXT NOT NULL, "
    "service_id TEXT NOT NULL, execution_id TEXT NOT NULL, revision INTEGER NOT NULL, "
    "state TEXT NOT NULL, fence INTEGER NOT NULL, body TEXT NOT NULL, "
    "checksum TEXT NOT NULL, UNIQUE(tenant_id, execution_id))",
    "CREATE TABLE events (sequence INTEGER PRIMARY KEY AUTOINCREMENT, "
    "lease_id TEXT NOT NULL REFERENCES ownership(lease_id), body TEXT NOT NULL)",
)


class SQLiteOwnershipJournal:
    """Synchronous local reference: atomic metadata+event writes and session fencing.

    Creation is explicit/exclusive; reopen requires an externally retained store ID.
    No code, input bodies, credentials or raw ownership token is persisted. Local
    reopen/rollback tests are not power-loss, disk-tamper or distributed acceptance.
    """

    def __init__(
        self,
        path: Path,
        *,
        create: bool = False,
        expected_store_id: str | None = None,
        config: OwnershipStoreConfig | None = None,
    ) -> None:
        if (
            not isinstance(path, Path)
            or type(create) is not bool
            or (create and expected_store_id is not None)
            or (not create and expected_store_id is None)
        ):
            raise InvalidInputError()
        if expected_store_id is not None:
            validate_contract(JournalSession, {"store_id": expected_store_id, "fence": 1})
        requested = validate_contract(
            OwnershipStoreConfig, OwnershipStoreConfig() if config is None else config
        )
        self._config = requested
        self._poisoned = False
        self._ready = False
        try:
            resolved = path.resolve()
            if create:
                with resolved.open("xb"):
                    pass
            self._connection = sqlite3.connect(
                resolved.as_uri() + "?mode=rw", uri=True, isolation_level=None, timeout=0.1
            )
            self._connection.row_factory = sqlite3.Row
            if not create and self._meta()["store_id"] != expected_store_id:
                raise VerificationFailedError()
            self._connection.execute("PRAGMA foreign_keys=ON")
            if create:
                self._connection.execute("PRAGMA journal_mode=DELETE")
            self._connection.execute("PRAGMA synchronous=EXTRA")
            if (
                self._connection.execute("PRAGMA synchronous").fetchone()[0] != 3
                or self._connection.execute("PRAGMA journal_mode").fetchone()[0] != "delete"
                or self._connection.execute("PRAGMA foreign_keys").fetchone()[0] != 1
            ):
                raise VerificationFailedError()
            if create:
                with self._transaction() as con:
                    for statement in _SCHEMA:
                        con.execute(statement)
                    con.execute(
                        "INSERT INTO journal_meta VALUES(1,?,?,?,?,?)",
                        (
                            "ownership-sqlite-v1",
                            uuid4().hex,
                            0,
                            requested.max_records,
                            requested.max_events,
                        ),
                    )
            meta = self._meta()
            persisted = validate_contract(
                OwnershipStoreConfig,
                {"max_records": meta["max_records"], "max_events": meta["max_events"]},
            )
            if config is not None and persisted != requested:
                raise InvalidInputError()
            self._config = persisted
            self.store_id: str = meta["store_id"]
            if expected_store_id is not None and self.store_id != expected_store_id:
                raise VerificationFailedError()
            if (
                self._connection.execute("SELECT count(*) FROM ownership").fetchone()[0]
                > persisted.max_records
                or self._connection.execute("SELECT count(*) FROM events").fetchone()[0]
                > persisted.max_events
            ):
                raise VerificationFailedError()
            if self._connection.execute("PRAGMA foreign_key_check").fetchone() is not None:
                raise VerificationFailedError()
            self._ready = True
        except (sqlite3.Error, OSError):
            if hasattr(self, "_connection"):
                self._connection.close()
            raise ProviderUnavailableError() from None
        except BaseException:
            if hasattr(self, "_connection"):
                self._connection.close()
            raise

    def close(self) -> None:
        self._connection.close()

    def _rollback(self) -> bool:
        try:
            if self._connection.in_transaction:
                self._connection.execute("ROLLBACK")
            return not self._connection.in_transaction
        except sqlite3.Error:
            return False

    def _retire(self) -> None:
        self._poisoned = True
        try:
            self._connection.close()
        except sqlite3.Error:
            pass

    @contextmanager
    def _transaction(self) -> Iterator[sqlite3.Connection]:
        if self._poisoned:
            raise ProviderUnavailableError()
        phase = "BEGIN"
        try:
            self._connection.execute("BEGIN IMMEDIATE")
            phase = "BODY"
            yield self._connection
            phase = "COMMIT"
            self._connection.execute("COMMIT")
        except sqlite3.IntegrityError:
            if not self._rollback() or phase == "COMMIT":
                self._retire()
            raise VerificationFailedError() from None
        except sqlite3.Error:
            if not self._rollback() or phase == "COMMIT":
                self._retire()
            raise ProviderUnavailableError() from None
        except BaseException:
            if not self._rollback() or phase == "COMMIT":
                self._retire()
            raise

    def _meta(self) -> sqlite3.Row:
        row = self._connection.execute("SELECT * FROM journal_meta WHERE id=1").fetchone()
        if (
            not isinstance(row, sqlite3.Row)
            or row["version"] != "ownership-sqlite-v1"
            or type(row["fence"]) is not int
            or row["fence"] < 0
        ):
            raise VerificationFailedError()
        try:
            validate_contract(
                JournalSession, {"store_id": row["store_id"], "fence": max(1, row["fence"])}
            )
        except InvalidInputError:
            raise VerificationFailedError() from None
        if self._ready and (
            row["store_id"] != self.store_id
            or row["max_records"] != self._config.max_records
            or row["max_events"] != self._config.max_events
        ):
            raise VerificationFailedError()
        return row

    def _session(self, session: JournalSession) -> None:
        session = validate_contract(JournalSession, session)
        meta = self._meta()
        if self._connection.execute("PRAGMA foreign_key_check").fetchone() is not None:
            raise VerificationFailedError()
        if session.store_id != meta["store_id"] or session.fence != meta["fence"]:
            raise ForbiddenError()

    def _room(self, events: int = 1) -> None:
        count = self._connection.execute("SELECT count(*) FROM events").fetchone()[0]
        if count + events > self._config.max_events:
            raise BudgetExceededError()

    def _decode(self, row: sqlite3.Row | None) -> OwnershipRecord:
        if row is None:
            raise ForbiddenError()
        body = row["body"]
        if (
            not isinstance(body, str)
            or len(body.encode("utf-8")) > 65_536
            or sha256(body.encode()).hexdigest() != row["checksum"]
        ):
            raise VerificationFailedError()
        try:
            record = OwnershipRecord.model_validate(parse_json(body))
        except (ValueError, RecursionError):
            raise VerificationFailedError() from None
        expected = (
            record.lease_id,
            record.tenant_id,
            record.service_id,
            record.execution_id,
            record.revision,
            record.state,
            record.writer_fence,
        )
        if expected != tuple(
            row[key]
            for key in (
                "lease_id",
                "tenant_id",
                "service_id",
                "execution_id",
                "revision",
                "state",
                "fence",
            )
        ):
            raise VerificationFailedError()
        if record.store_id != self.store_id:
            raise VerificationFailedError()
        if record.writer_fence > self._meta()["fence"]:
            raise VerificationFailedError()
        self._audit(record)
        return record

    def _audit(self, record: OwnershipRecord) -> tuple[OwnershipEvent, ...]:
        rows = self._connection.execute(
            "SELECT sequence,body FROM events WHERE lease_id=? ORDER BY sequence LIMIT ?",
            (record.lease_id, self._config.max_events + 1),
        ).fetchall()
        if len(rows) != record.revision or len(rows) > self._config.max_events:
            raise VerificationFailedError()
        events: list[OwnershipEvent] = []
        try:
            for revision, row in enumerate(rows, 1):
                if not isinstance(row["body"], str) or len(row["body"].encode()) > 4096:
                    raise VerificationFailedError()
                data = parse_json(row["body"])
                if not isinstance(data, dict) or set(data) != set(OwnershipEvent.model_fields) - {
                    "sequence"
                }:
                    raise VerificationFailedError()
                event = OwnershipEvent.model_validate({**data, "sequence": row["sequence"]})
                if (
                    event.lease_id != record.lease_id
                    or event.revision != revision
                    or event.writer_fence > record.writer_fence
                    or (events and event.writer_fence < events[-1].writer_fence)
                ):
                    raise VerificationFailedError()
                events.append(event)
        except (ValueError, TypeError, RecursionError):
            raise VerificationFailedError() from None
        if events[-1].state != record.state or events[-1].writer_fence != record.writer_fence:
            raise VerificationFailedError()
        return tuple(events)

    def _body(self, record: OwnershipRecord) -> tuple[str, str]:
        body = canonical_json(record.model_dump(mode="json"))
        if len(body.encode()) > 65_536:
            raise InvalidInputError()
        return body, sha256(body.encode()).hexdigest()

    def _event(self, record: OwnershipRecord, actor: str) -> None:
        event = validate_contract(
            OwnershipEvent,
            {
                "sequence": 1,
                "lease_id": record.lease_id,
                "actor": actor,
                "state": record.state,
                "revision": record.revision,
                "writer_fence": record.writer_fence,
            },
        )
        self._connection.execute(
            "INSERT INTO events(lease_id, body) VALUES(?,?)",
            (record.lease_id, canonical_json(event.model_dump(exclude={"sequence"}))),
        )

    def _check_claim_extensions(self) -> None:
        """Optional local-reference tables must validate inside the takeover transaction."""

    def claim(self) -> JournalSession:
        with self._transaction() as con:
            self._check_claim_extensions()
            meta = self._meta()
            if con.execute("PRAGMA foreign_key_check").fetchone() is not None:
                raise VerificationFailedError()
            if (
                con.execute("SELECT count(*) FROM ownership").fetchone()[0]
                > self._config.max_records
            ):
                raise VerificationFailedError()
            if meta["fence"] >= 9_223_372_036_854_775_807:
                raise BudgetExceededError()
            fence = meta["fence"] + 1
            records = [
                self._decode(row)
                for row in con.execute("SELECT * FROM ownership ORDER BY lease_id").fetchall()
            ]
            unresolved = [record for record in records if record.state != "CLEANED"]
            self._room(len(unresolved))
            for before in unresolved:
                after = OwnershipRecord.model_validate(
                    before.model_dump()
                    | {
                        "state": "QUARANTINED",
                        "commands_sealed": True,
                        "revision": before.revision + 1,
                        "writer_fence": fence,
                    }
                )
                validate_ownership_transition(before, after)
                body, checksum = self._body(after)
                con.execute(
                    "UPDATE ownership SET revision=?,state=?,fence=?,body=?,checksum=? "
                    "WHERE lease_id=?",
                    (after.revision, after.state, fence, body, checksum, after.lease_id),
                )
                self._event(after, "system-recovery")
            con.execute("UPDATE journal_meta SET fence=? WHERE id=1", (fence,))
            return JournalSession(store_id=meta["store_id"], fence=fence)

    def reserve(
        self, session: JournalSession, record: OwnershipRecord, actor: str
    ) -> OwnershipRecord:
        record = validate_contract(OwnershipRecord, record)
        with self._transaction() as con:
            self._session(session)
            if (
                record.state != "CREATE_PENDING"
                or record.revision != 1
                or record.writer_fence != session.fence
                or record.store_id != session.store_id
            ):
                raise InvalidInputError()
            if (
                con.execute("SELECT count(*) FROM ownership").fetchone()[0]
                >= self._config.max_records
            ):
                raise BudgetExceededError()
            self._room()
            body, checksum = self._body(record)
            con.execute(
                "INSERT INTO ownership VALUES(?,?,?,?,?,?,?,?,?)",
                (
                    record.lease_id,
                    record.tenant_id,
                    record.service_id,
                    record.execution_id,
                    record.revision,
                    record.state,
                    record.writer_fence,
                    body,
                    checksum,
                ),
            )
            self._event(record, actor)
            return record

    def load(
        self, session: JournalSession, tenant_id: str, service_id: str, lease_id: str
    ) -> OwnershipRecord:
        with self._transaction() as con:
            self._session(session)
            return self._decode(
                con.execute(
                    "SELECT * FROM ownership WHERE lease_id=? AND tenant_id=? AND service_id=?",
                    (lease_id, tenant_id, service_id),
                ).fetchone()
            )

    def replace(
        self, session: JournalSession, expected_revision: int, record: OwnershipRecord, actor: str
    ) -> OwnershipRecord:
        record = validate_contract(OwnershipRecord, record)
        with self._transaction() as con:
            self._session(session)
            before = self._decode(
                con.execute(
                    "SELECT * FROM ownership WHERE lease_id=? AND tenant_id=? AND service_id=?",
                    (record.lease_id, record.tenant_id, record.service_id),
                ).fetchone()
            )
            if (
                type(expected_revision) is not int
                or before.revision != expected_revision
                or record.writer_fence != session.fence
                or record.store_id != session.store_id
            ):
                raise VerificationFailedError()
            try:
                validate_ownership_transition(before, record)
            except ValueError:
                raise VerificationFailedError() from None
            self._room()
            body, checksum = self._body(record)
            changed = con.execute(
                "UPDATE ownership SET revision=?,state=?,fence=?,body=?,checksum=? "
                "WHERE lease_id=? AND revision=?",
                (
                    record.revision,
                    record.state,
                    record.writer_fence,
                    body,
                    checksum,
                    record.lease_id,
                    expected_revision,
                ),
            ).rowcount
            if changed != 1:
                raise VerificationFailedError()
            self._event(record, actor)
            return record

    def events(
        self, session: JournalSession, tenant_id: str, service_id: str
    ) -> tuple[OwnershipEvent, ...]:
        with self._transaction() as con:
            self._session(session)
            rows = con.execute(
                "SELECT * FROM ownership WHERE tenant_id=? AND service_id=?",
                (tenant_id, service_id),
            ).fetchall()
            events = [event for row in rows for event in self._audit(self._decode(row))]
            return tuple(sorted(events, key=lambda event: event.sequence))
