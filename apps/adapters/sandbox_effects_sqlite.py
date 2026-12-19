"""Local durable synthetic backend/reference; only metadata and fake receipts are written."""

import asyncio
import sqlite3
from collections.abc import Callable
from hashlib import sha256
from pathlib import Path
from typing import Literal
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
    BridgeIntent,
    JournalSession,
    OwnershipRecord,
    OwnershipStoreConfig,
)
from aegis.core.sandbox_effects import (
    AuthorityCheck,
    EffectAdmission,
    EffectKind,
    EffectState,
    FakeEffectReceipt,
    ownership_origin_matches,
    receipt_matches,
    validate_effect_transition,
)
from apps.adapters.sandbox_ownership_sqlite import SQLiteOwnershipJournal

_SCHEMA = (
    "CREATE TABLE effect_meta (id INTEGER PRIMARY KEY CHECK(id=1), "
    "version TEXT NOT NULL, store_id TEXT NOT NULL, max_effects INTEGER NOT NULL)",
    "CREATE TABLE effect_admissions (effect_id TEXT PRIMARY KEY, "
    "lease_id TEXT NOT NULL REFERENCES ownership(lease_id), effect TEXT NOT NULL, "
    "body TEXT NOT NULL, checksum TEXT NOT NULL, UNIQUE(lease_id,effect))",
    "CREATE TABLE effect_events (effect_id TEXT NOT NULL REFERENCES effect_admissions(effect_id), "
    "revision INTEGER NOT NULL, body TEXT NOT NULL, checksum TEXT NOT NULL, "
    "PRIMARY KEY(effect_id,revision))",
    "CREATE TABLE fake_effect_receipts (effect_id TEXT PRIMARY KEY "
    "REFERENCES effect_admissions(effect_id), body TEXT NOT NULL, checksum TEXT NOT NULL)",
)


class SQLiteFakeEffectJournal(SQLiteOwnershipJournal):
    """Explicit new-file extension; never auto-migrates an older ownership journal.

    Backend effects here are rows in this same local SQLite transaction domain.
    This does not implement a distributed fence or an actual launcher backend.
    """

    _extension_version = "sandbox-fake-effects-v1"

    def __init__(
        self,
        path: Path,
        *,
        create: bool = False,
        expected_store_id: str | None = None,
        config: OwnershipStoreConfig | None = None,
    ) -> None:
        super().__init__(path, create=create, expected_store_id=expected_store_id, config=config)
        try:
            with self._transaction() as con:
                if create:
                    self._create_effect_schema(con)
                self._check_claim_extensions()
        except BaseException:
            self.close()
            raise

    def _create_effect_schema(self, con: sqlite3.Connection) -> None:
        for statement in _SCHEMA:
            con.execute(statement)
        con.execute(
            "INSERT INTO effect_meta VALUES(1,?,?,?)",
            (self._extension_version, self.store_id, self._config.max_records * 2),
        )

    def _extension(self) -> None:
        row = self._connection.execute("SELECT * FROM effect_meta WHERE id=1").fetchone()
        if row is None or (row["version"], row["store_id"], row["max_effects"]) != (
            self._extension_version,
            self.store_id,
            self._config.max_records * 2,
        ):
            raise VerificationFailedError()
        for table, limit in (
            ("effect_admissions", self._config.max_records * 2),
            ("effect_events", self._config.max_records * 8),
            ("fake_effect_receipts", self._config.max_records * 2),
        ):
            # Table identifiers come exclusively from this fixed internal tuple.
            if self._connection.execute(f"SELECT count(*) FROM {table}").fetchone()[0] > limit:
                raise VerificationFailedError()
        if self._connection.execute("PRAGMA foreign_key_check").fetchone() is not None:
            raise VerificationFailedError()

    def _check_claim_extensions(self) -> None:
        self._extension()
        for row in self._connection.execute("SELECT * FROM effect_admissions").fetchall():
            self._decode_effect(row)

    def _session(self, session: JournalSession) -> None:
        super()._session(session)
        self._extension()

    @staticmethod
    def _json(row: sqlite3.Row, *, limit: int = 65_536) -> object:
        body = row["body"]
        if not isinstance(body, str) or len(body.encode()) > limit:
            raise VerificationFailedError()
        if sha256(body.encode()).hexdigest() != row["checksum"]:
            raise VerificationFailedError()
        try:
            return parse_json(body)
        except (ValueError, RecursionError):
            raise VerificationFailedError() from None

    def _current_owner(self, owner: OwnershipRecord) -> OwnershipRecord:
        return self._decode(
            self._connection.execute(
                "SELECT * FROM ownership WHERE lease_id=? AND tenant_id=? AND service_id=?",
                (owner.lease_id, owner.tenant_id, owner.service_id),
            ).fetchone()
        )

    def _receipt(self, admission: EffectAdmission) -> FakeEffectReceipt | None:
        row = self._connection.execute(
            "SELECT * FROM fake_effect_receipts WHERE effect_id=?", (admission.effect_id,)
        ).fetchone()
        if row is None:
            return None
        try:
            receipt = FakeEffectReceipt.model_validate(self._json(row, limit=8192))
        except ValueError:
            raise VerificationFailedError() from None
        if not receipt_matches(admission, receipt):
            raise VerificationFailedError()
        return receipt

    def _decode_effect(self, row: sqlite3.Row | None) -> EffectAdmission:
        if row is None:
            raise ForbiddenError()
        try:
            admission = EffectAdmission.model_validate(self._json(row))
            if (row["effect_id"], row["lease_id"], row["effect"]) != (
                admission.effect_id,
                admission.ownership.lease_id,
                admission.effect,
            ):
                raise VerificationFailedError()
            current = self._current_owner(admission.ownership)
            if (
                not ownership_origin_matches(admission.ownership, current)
                or admission.session.fence > self._meta()["fence"]
            ):
                raise VerificationFailedError()
            ownership_history = self._audit(current)
            if admission.ownership.revision > len(ownership_history):
                raise VerificationFailedError()
            issued = ownership_history[admission.ownership.revision - 1]
            if (issued.state, issued.writer_fence) != (
                admission.ownership.state,
                admission.ownership.writer_fence,
            ):
                raise VerificationFailedError()
            history = self._connection.execute(
                "SELECT * FROM effect_events WHERE effect_id=? ORDER BY revision LIMIT 5",
                (admission.effect_id,),
            ).fetchall()
            if len(history) != admission.revision:
                raise VerificationFailedError()
            previous: EffectAdmission | None = None
            for revision, event in enumerate(history, 1):
                entry = EffectAdmission.model_validate(self._json(event))
                if entry.revision != revision or event["revision"] != revision:
                    raise VerificationFailedError()
                if previous is None:
                    if entry.state != "ADMITTED":
                        raise VerificationFailedError()
                else:
                    validate_effect_transition(previous, entry)
                previous = entry
            if previous != admission:
                raise VerificationFailedError()
            receipt = self._receipt(admission)
            if (admission.state == "APPLIED" and admission.outcome != receipt) or (
                admission.state in {"ADMITTED", "ABORTED"} and receipt is not None
            ):
                raise VerificationFailedError()
            if receipt is not None and admission.effect == "START":
                row_create = self._connection.execute(
                    "SELECT * FROM effect_admissions WHERE lease_id=? AND effect='CREATE'",
                    (admission.ownership.lease_id,),
                ).fetchone()
                if row_create is None:
                    raise VerificationFailedError()
                created = self._decode_effect(row_create)
                if (
                    created.state != "APPLIED"
                    or created.outcome is None
                    or created.outcome.resource_id != receipt.resource_id
                ):
                    raise VerificationFailedError()
        except (ValueError, RecursionError):
            raise VerificationFailedError() from None
        return admission

    def _effect(self, effect_id: str) -> EffectAdmission:
        return self._decode_effect(
            self._connection.execute(
                "SELECT * FROM effect_admissions WHERE effect_id=?", (effect_id,)
            ).fetchone()
        )

    def load_effect(
        self, session: JournalSession, owner: OwnershipRecord, effect: EffectKind
    ) -> EffectAdmission:
        owner = validate_contract(OwnershipRecord, owner)
        if not isinstance(effect, str) or effect not in {"CREATE", "START"}:
            raise InvalidInputError()
        with self._transaction():
            self._session(session)
            if self._current_owner(owner) != owner:
                raise VerificationFailedError()
            return self._decode_effect(
                self._connection.execute(
                    "SELECT * FROM effect_admissions WHERE lease_id=? AND effect=?",
                    (owner.lease_id, effect),
                ).fetchone()
            )

    @staticmethod
    def _authorize(authorize: Callable[[], object]) -> None:
        if not callable(authorize) or authorize() is not None:
            raise ForbiddenError()

    def _active(self, admission: EffectAdmission) -> None:
        self._session(admission.session)
        if self._current_owner(admission.ownership) != admission.ownership:
            raise VerificationFailedError()

    def _write_effect(
        self, after: EffectAdmission, before: EffectAdmission | None = None
    ) -> EffectAdmission:
        if before is not None:
            validate_effect_transition(before, after)
        raw = canonical_json(after.model_dump(mode="json"))
        if len(raw.encode()) > 65_536:
            raise BudgetExceededError()
        checksum = sha256(raw.encode()).hexdigest()
        if before is None:
            self._connection.execute(
                "INSERT INTO effect_admissions VALUES(?,?,?,?,?)",
                (
                    after.effect_id,
                    after.ownership.lease_id,
                    after.effect,
                    raw,
                    checksum,
                ),
            )
        else:
            changed = self._connection.execute(
                "UPDATE effect_admissions SET body=?,checksum=? WHERE effect_id=? AND body=?",
                (raw, checksum, after.effect_id, canonical_json(before.model_dump(mode="json"))),
            ).rowcount
            if changed != 1:
                raise VerificationFailedError()
        self._connection.execute(
            "INSERT INTO effect_events VALUES(?,?,?,?)",
            (
                after.effect_id,
                after.revision,
                raw,
                checksum,
            ),
        )
        return after

    def _move(
        self, before: EffectAdmission, state: EffectState, outcome: FakeEffectReceipt | None = None
    ) -> EffectAdmission:
        after = EffectAdmission.model_validate(
            before.model_dump()
            | {
                "state": state,
                "revision": before.revision + 1,
                "outcome": outcome,
            }
        )
        return self._write_effect(after, before)

    def admit_effect(
        self,
        session: JournalSession,
        intent: BridgeIntent,
        consumer_id: str,
        authorize: AuthorityCheck,
    ) -> EffectAdmission:
        intent = validate_contract(BridgeIntent, intent)
        admission = validate_contract(
            EffectAdmission,
            {
                "effect_id": uuid4().hex,
                "effect": intent.effect,
                "consumer_id": consumer_id,
                "session": session,
                "ownership": intent.record,
            },
        )
        if session != intent.session:
            raise VerificationFailedError()
        with self._transaction():
            self._active(admission)
            self._authorize(authorize)
            self._active(admission)
            if (
                self._connection.execute("SELECT count(*) FROM effect_admissions").fetchone()[0]
                >= self._config.max_records * 2
            ):
                raise BudgetExceededError()
            return self._write_effect(admission)

    def begin_effect(
        self, session: JournalSession, admission: EffectAdmission, authorize: AuthorityCheck
    ) -> EffectAdmission:
        admission = validate_contract(EffectAdmission, admission)
        with self._transaction():
            self._session(session)
            if self._effect(admission.effect_id) != admission or admission.state != "ADMITTED":
                raise VerificationFailedError()
            self._active(admission)
            self._authorize(authorize)
            self._active(admission)
            return self._move(admission, "DISPATCHING")

    def record_fake_effect(
        self, admission: EffectAdmission, authorize: AuthorityCheck
    ) -> FakeEffectReceipt:
        """Atomic synthetic fence check + fake mutation; no remote side effect exists."""
        admission = validate_contract(EffectAdmission, admission)
        with self._transaction():
            self._active(admission)
            if self._effect(admission.effect_id) != admission or admission.state != "DISPATCHING":
                raise VerificationFailedError()
            self._authorize(authorize)
            self._active(admission)
            if self._receipt(admission) is not None:
                raise VerificationFailedError()
            resource_id = uuid4().hex
            if admission.effect == "START":
                created = self._decode_effect(
                    self._connection.execute(
                        "SELECT * FROM effect_admissions WHERE lease_id=? AND effect='CREATE'",
                        (admission.ownership.lease_id,),
                    ).fetchone()
                )
                if (
                    created.state != "APPLIED"
                    or created.outcome is None
                    or created.outcome.resource_id != admission.ownership.resource_id
                ):
                    raise VerificationFailedError()
                resource_id = created.outcome.resource_id
            receipt = FakeEffectReceipt(
                effect_id=admission.effect_id,
                effect=admission.effect,
                store_id=admission.session.store_id,
                lease_id=admission.ownership.lease_id,
                runtime_instance_id=admission.ownership.runtime_instance_id,
                plan_checksum=admission.ownership.plan_checksum,
                writer_fence=admission.session.fence,
                ownership_revision=admission.ownership.revision,
                resource_id=resource_id,
            )
            raw = canonical_json(receipt.model_dump(mode="json"))
            self._connection.execute(
                "INSERT INTO fake_effect_receipts VALUES(?,?,?)",
                (
                    receipt.effect_id,
                    raw,
                    sha256(raw.encode()).hexdigest(),
                ),
            )
            return receipt

    def complete_effect(
        self, session: JournalSession, admission: EffectAdmission, receipt: FakeEffectReceipt
    ) -> EffectAdmission:
        admission = validate_contract(EffectAdmission, admission)
        receipt = validate_contract(FakeEffectReceipt, receipt)
        if session != admission.session:
            raise ForbiddenError()
        with self._transaction():
            self._session(session)
            if (
                self._effect(admission.effect_id) != admission
                or admission.state != "DISPATCHING"
                or self._receipt(admission) != receipt
            ):
                raise VerificationFailedError()
            return self._move(admission, "APPLIED", receipt)

    def abandon_effect(self, session: JournalSession, admission: EffectAdmission) -> None:
        admission = validate_contract(EffectAdmission, admission)
        with self._transaction():
            self._session(session)
            before = self._effect(admission.effect_id)
            mutable = {"state", "revision", "outcome"}
            if admission.session != session or before.model_dump(
                exclude=mutable
            ) != admission.model_dump(exclude=mutable):
                raise VerificationFailedError()
            if before.state in {"ADMITTED", "DISPATCHING"}:
                self._move(before, "ABORTED" if before.state == "ADMITTED" else "UNKNOWN")

    def recover_effect(
        self,
        session: JournalSession,
        owner: OwnershipRecord,
        effect: EffectKind,
        authorize: AuthorityCheck,
    ) -> EffectAdmission:
        owner = validate_contract(OwnershipRecord, owner)
        with self._transaction():
            self._session(session)
            if self._current_owner(owner) != owner:
                raise VerificationFailedError()
            self._authorize(authorize)
            if self._current_owner(owner) != owner:
                raise VerificationFailedError()
            before = self._decode_effect(
                self._connection.execute(
                    "SELECT * FROM effect_admissions WHERE lease_id=? AND effect=?",
                    (owner.lease_id, effect),
                ).fetchone()
            )
            if before.state in {"APPLIED", "ABORTED"}:
                return before
            receipt = self._receipt(before)
            return self._move(before, "APPLIED" if receipt is not None else "ABORTED", receipt)


class SQLiteFakeEffectBackend:
    """No code/daemon/socket/remote I/O: an async scheduling point then one metadata write."""

    mode: Literal["synthetic-only"] = "synthetic-only"

    def __init__(self, journal: SQLiteFakeEffectJournal) -> None:
        self._journal = journal

    async def apply(
        self, admission: EffectAdmission, authorize: AuthorityCheck
    ) -> FakeEffectReceipt:
        await asyncio.sleep(0)
        try:
            return self._journal.record_fake_effect(admission, authorize)
        except (ForbiddenError, VerificationFailedError, BudgetExceededError):
            raise
        except sqlite3.Error:
            raise ProviderUnavailableError() from None
