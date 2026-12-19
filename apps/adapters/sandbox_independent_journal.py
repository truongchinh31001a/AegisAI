"""Admission/acknowledgement store. It contains cached evidence, never backend effects."""

import sqlite3
from hashlib import sha256
from pathlib import Path

from aegis.core.contracts import validate_contract
from aegis.core.errors import ForbiddenError, VerificationFailedError
from aegis.core.json import canonical_json
from aegis.core.sandbox_backend import BackendObservation, effect_binding
from aegis.core.sandbox_bridge import JournalSession, OwnershipRecord, OwnershipStoreConfig
from aegis.core.sandbox_effects import (
    AuthorityCheck,
    EffectAdmission,
    EffectKind,
    FakeEffectReceipt,
    ownership_origin_matches,
)
from apps.adapters.sandbox_effects_sqlite import SQLiteFakeEffectJournal


class SQLiteIndependentEffectJournal(SQLiteFakeEffectJournal):
    _extension_version = "sandbox-independent-effects-v1"

    def __init__(
        self,
        path: Path,
        *,
        backend_id: str,
        create: bool = False,
        expected_store_id: str | None = None,
        config: OwnershipStoreConfig | None = None,
    ) -> None:
        self._backend_id = validate_contract(
            JournalSession, {"store_id": backend_id, "fence": 1}
        ).store_id
        super().__init__(path, create=create, expected_store_id=expected_store_id, config=config)

    def _create_effect_schema(self, con: sqlite3.Connection) -> None:
        super()._create_effect_schema(con)
        con.execute(
            "CREATE TABLE backend_pin (id INTEGER PRIMARY KEY CHECK(id=1), "
            "backend_id TEXT NOT NULL)"
        )
        con.execute("INSERT INTO backend_pin VALUES(1,?)", (self._backend_id,))
        con.execute(
            "CREATE TABLE backend_acknowledgements (effect_id TEXT PRIMARY KEY "
            "REFERENCES effect_admissions(effect_id), body TEXT NOT NULL, checksum TEXT NOT NULL)"
        )

    @property
    def backend_id(self) -> str:
        return self._backend_id

    def _extension(self) -> None:
        super()._extension()
        row = self._connection.execute("SELECT backend_id FROM backend_pin WHERE id=1").fetchone()
        if row is None or row["backend_id"] != self._backend_id:
            raise VerificationFailedError()
        if (
            self._connection.execute("SELECT count(*) FROM backend_acknowledgements").fetchone()[0]
            > self._config.max_records * 2
        ):
            raise VerificationFailedError()

    def _proof(self, effect_id: str) -> BackendObservation | None:
        row = self._connection.execute(
            "SELECT * FROM backend_acknowledgements WHERE effect_id=?", (effect_id,)
        ).fetchone()
        if row is None:
            return None
        try:
            proof = BackendObservation.model_validate(self._json(row))
        except ValueError:
            raise VerificationFailedError() from None
        if (
            proof.fence.backend_id != self._backend_id
            or proof.fence.journal_store_id != self.store_id
            or proof.fence.journal_fence > self._meta()["fence"]
            or proof.state not in {"APPLIED", "ABORTED"}
            or proof.record is None
            or proof.record.binding.effect_id != effect_id
        ):
            raise VerificationFailedError()
        return proof

    def _decode_effect(self, row: sqlite3.Row | None) -> EffectAdmission:
        admission = super()._decode_effect(row)
        proof = self._proof(admission.effect_id)
        if admission.state in {"APPLIED", "ABORTED"}:
            if (
                proof is None
                or proof.record is None
                or proof.record.binding != effect_binding(admission)
                or proof.state != admission.state
                or proof.record.receipt != admission.outcome
            ):
                raise VerificationFailedError()
        elif proof is not None:
            raise VerificationFailedError()
        return admission

    def record_fake_effect(
        self, admission: EffectAdmission, authorize: AuthorityCheck
    ) -> FakeEffectReceipt:
        raise ForbiddenError()

    def complete_effect(
        self, session: JournalSession, admission: EffectAdmission, receipt: FakeEffectReceipt
    ) -> EffectAdmission:
        raise ForbiddenError()

    def recover_effect(
        self,
        session: JournalSession,
        owner: OwnershipRecord,
        effect: EffectKind,
        authorize: AuthorityCheck,
    ) -> EffectAdmission:
        raise ForbiddenError()

    def abandon_effect(self, session: JournalSession, admission: EffectAdmission) -> None:
        admission = validate_contract(EffectAdmission, admission)
        with self._transaction():
            self._session(session)
            current = self._effect(admission.effect_id)
            if admission.session != session or effect_binding(current) != effect_binding(admission):
                raise VerificationFailedError()
            # Local absence cannot establish ABORTED with an independent backend.
            if current.state == "DISPATCHING":
                self._move(current, "UNKNOWN")

    def acknowledge_backend(
        self,
        session: JournalSession,
        owner: OwnershipRecord,
        admission: EffectAdmission,
        observation: BackendObservation,
    ) -> EffectAdmission:
        owner = validate_contract(OwnershipRecord, owner)
        admission = validate_contract(EffectAdmission, admission)
        observation = validate_contract(BackendObservation, observation)
        record = observation.record
        if (
            record is None
            or observation.state not in {"APPLIED", "ABORTED"}
            or observation.fence.backend_id != self._backend_id
            or observation.fence.journal_store_id != self.store_id
            or observation.fence.journal_fence != session.fence
            or record.binding != effect_binding(admission)
            or not ownership_origin_matches(admission.ownership, owner)
        ):
            raise VerificationFailedError()
        with self._transaction():
            self._session(session)
            if self._current_owner(owner) != owner:
                raise VerificationFailedError()
            current = self._effect(admission.effect_id)
            if current != admission:
                raise VerificationFailedError()
            if current.state in {"APPLIED", "ABORTED"}:
                old = self._proof(current.effect_id)
                if old is None or old.record != record or current.state != record.state:
                    raise VerificationFailedError()
                return current
            if current.state == "ADMITTED" and observation.state == "APPLIED":
                # Inconsistent restore: never invent missing dispatch history.
                raise VerificationFailedError()
            raw = canonical_json(observation.model_dump(mode="json"))
            self._connection.execute(
                "INSERT INTO backend_acknowledgements VALUES(?,?,?)",
                (current.effect_id, raw, sha256(raw.encode()).hexdigest()),
            )
            if record.receipt is not None:
                receipt_raw = canonical_json(record.receipt.model_dump(mode="json"))
                # This legacy-shaped table is a receipt COPY, not the independent backend.
                self._connection.execute(
                    "INSERT INTO fake_effect_receipts VALUES(?,?,?)",
                    (current.effect_id, receipt_raw, sha256(receipt_raw.encode()).hexdigest()),
                )
            return self._move(
                current, "APPLIED" if record.state == "APPLIED" else "ABORTED", record.receipt
            )
