"""Independent durable fake backend. This module never opens an ownership journal."""

import asyncio
import sqlite3
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import datetime
from hashlib import sha256
from pathlib import Path
from typing import Literal
from uuid import uuid4

from pydantic import SecretStr

from aegis.core.contracts import validate_contract
from aegis.core.errors import (
    AegisError,
    BudgetExceededError,
    ForbiddenError,
    InvalidInputError,
    ProviderUnavailableError,
    VerificationFailedError,
)
from aegis.core.json import canonical_json, parse_json
from aegis.core.sandbox_backend import (
    BackendFence,
    BackendObservation,
    BackendRecord,
    IndependentBackendConfig,
    effect_binding,
    validate_backend_transition,
)
from aegis.core.sandbox_bridge import BridgeAuthenticator, BridgePolicy, BridgeScope, JournalSession
from aegis.core.sandbox_effects import (
    AuthorityCheck,
    EffectAdmission,
    EffectKind,
    FakeEffectReceipt,
    ownership_origin_matches,
)
from aegis.core.sandbox_runtime import RuntimeLease
from aegis.sandbox.backend_authority import FakeBackendAuthority

_SCHEMA = (
    "CREATE TABLE backend_meta (id INTEGER PRIMARY KEY CHECK(id=1), version TEXT NOT NULL, "
    "backend_id TEXT NOT NULL, journal_id TEXT NOT NULL, epoch INTEGER NOT NULL, "
    "journal_fence INTEGER NOT NULL, phase TEXT NOT NULL, "
    "max_commands INTEGER NOT NULL, max_epochs INTEGER NOT NULL)",
    "CREATE TABLE backend_epochs (epoch INTEGER PRIMARY KEY, "
    "journal_fence INTEGER NOT NULL, phase TEXT NOT NULL)",
    "CREATE TABLE backend_commands (effect_id TEXT PRIMARY KEY, lease_id TEXT NOT NULL, "
    "effect TEXT NOT NULL, service_id TEXT NOT NULL, tenant_id TEXT NOT NULL, "
    "execution_id TEXT NOT NULL, body TEXT NOT NULL, checksum TEXT NOT NULL, "
    "UNIQUE(lease_id,effect), UNIQUE(tenant_id,execution_id,effect))",
    "CREATE TABLE backend_events (effect_id TEXT NOT NULL REFERENCES backend_commands(effect_id), "
    "revision INTEGER NOT NULL, body TEXT NOT NULL, checksum TEXT NOT NULL, "
    "PRIMARY KEY(effect_id,revision))",
    "CREATE TABLE backend_outcomes (effect_id TEXT PRIMARY KEY "
    "REFERENCES backend_commands(effect_id), "
    "body TEXT NOT NULL, checksum TEXT NOT NULL)",
)


class SQLiteIndependentFakeBackend:
    mode: Literal["synthetic-only"] = "synthetic-only"

    def __init__(
        self,
        path: Path,
        *,
        backend_id: str,
        journal_store_id: str,
        authenticator: BridgeAuthenticator,
        policy: BridgePolicy,
        clock: Callable[[], datetime],
        create: bool = False,
        config: IndependentBackendConfig | None = None,
    ) -> None:
        if not isinstance(path, Path) or type(create) is not bool:
            raise InvalidInputError()
        for pin in (backend_id, journal_store_id):
            validate_contract(JournalSession, {"store_id": pin, "fence": 1})
        self._backend_id, self._journal_id = backend_id, journal_store_id
        self._config = validate_contract(
            IndependentBackendConfig, IndependentBackendConfig() if config is None else config
        )
        self._authority = FakeBackendAuthority(
            authenticator=authenticator, policy=policy, clock=clock
        )
        self._poisoned = False
        try:
            resolved = path.resolve()
            if create:
                with resolved.open("xb"):
                    pass
            self._connection = sqlite3.connect(
                resolved.as_uri() + "?mode=rw", uri=True, isolation_level=None, timeout=0.1
            )
            self._connection.row_factory = sqlite3.Row
            if not create:
                raw = self._connection.execute("SELECT * FROM backend_meta WHERE id=1").fetchone()
                if raw is None or (raw["version"], raw["backend_id"], raw["journal_id"]) != (
                    "independent-fake-backend-v1",
                    backend_id,
                    journal_store_id,
                ):
                    raise VerificationFailedError()
                persisted = validate_contract(
                    IndependentBackendConfig,
                    {"max_commands": raw["max_commands"], "max_epochs": raw["max_epochs"]},
                )
                if config is not None and persisted != self._config:
                    raise InvalidInputError()
                self._config = persisted
            self._connection.execute("PRAGMA foreign_keys=ON")
            if create:
                self._connection.execute("PRAGMA journal_mode=DELETE")
            self._connection.execute("PRAGMA synchronous=EXTRA")
            if (
                self._connection.execute("PRAGMA journal_mode").fetchone()[0] != "delete"
                or self._connection.execute("PRAGMA synchronous").fetchone()[0] != 3
                or self._connection.execute("PRAGMA foreign_keys").fetchone()[0] != 1
            ):
                raise VerificationFailedError()
            with self._transaction() as con:
                if create:
                    for sql in _SCHEMA:
                        con.execute(sql)
                    con.execute(
                        "INSERT INTO backend_meta VALUES(1,?,?,?,?,?,?,?,?)",
                        (
                            "independent-fake-backend-v1",
                            backend_id,
                            journal_store_id,
                            0,
                            0,
                            "SEALED",
                            self._config.max_commands,
                            self._config.max_epochs,
                        ),
                    )
                self._validate_all()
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

    @property
    def backend_id(self) -> str:
        return self._backend_id

    @property
    def journal_store_id(self) -> str:
        return self._journal_id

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
        except BaseException as error:
            rolled_back = False
            try:
                if self._connection.in_transaction:
                    self._connection.execute("ROLLBACK")
                rolled_back = not self._connection.in_transaction
            except sqlite3.Error:
                pass
            if not rolled_back or phase == "COMMIT":
                self._poisoned = True
                try:
                    self._connection.close()
                except sqlite3.Error:
                    pass
            if isinstance(error, sqlite3.IntegrityError):
                raise VerificationFailedError() from None
            if isinstance(error, AegisError):
                raise
            if isinstance(error, Exception):
                raise ProviderUnavailableError() from None
            raise

    def _meta(self) -> sqlite3.Row:
        m: sqlite3.Row | None = self._connection.execute(
            "SELECT * FROM backend_meta WHERE id=1"
        ).fetchone()
        if m is None or (
            m["version"],
            m["backend_id"],
            m["journal_id"],
            m["max_commands"],
            m["max_epochs"],
        ) != (
            "independent-fake-backend-v1",
            self._backend_id,
            self._journal_id,
            self._config.max_commands,
            self._config.max_epochs,
        ):
            raise VerificationFailedError()
        if (
            type(m["epoch"]) is not int
            or not 0 <= m["epoch"] <= self._config.max_epochs
            or type(m["journal_fence"]) is not int
            or m["journal_fence"] < 0
            or m["phase"] not in {"SEALED", "ACTIVE"}
        ):
            raise VerificationFailedError()
        epochs = self._connection.execute(
            "SELECT * FROM backend_epochs ORDER BY epoch LIMIT ?", (self._config.max_epochs + 1,)
        ).fetchall()
        if len(epochs) != m["epoch"]:
            raise VerificationFailedError()
        floor = 0
        for index, e in enumerate(epochs, 1):
            if (
                e["epoch"] != index
                or type(e["journal_fence"]) is not int
                or e["journal_fence"] < floor
                or e["phase"] not in {"SEALED", "ACTIVE"}
                or (e["phase"] == "ACTIVE" and e["journal_fence"] == 0)
            ):
                raise VerificationFailedError()
            floor = e["journal_fence"]
        if (epochs and (epochs[-1]["phase"], floor) != (m["phase"], m["journal_fence"])) or (
            not epochs and (m["phase"], m["journal_fence"]) != ("SEALED", 0)
        ):
            raise VerificationFailedError()
        for table, cap in (
            ("backend_commands", self._config.max_commands),
            ("backend_events", self._config.max_commands * 3),
            ("backend_outcomes", self._config.max_commands),
        ):
            if self._connection.execute(f"SELECT count(*) FROM {table}").fetchone()[0] > cap:
                raise VerificationFailedError()
        if self._connection.execute("PRAGMA foreign_key_check").fetchone() is not None:
            raise VerificationFailedError()
        return m

    def _fence(self, meta: sqlite3.Row | None = None) -> BackendFence:
        m = self._meta() if meta is None else meta
        return validate_contract(
            BackendFence,
            {
                "backend_id": m["backend_id"],
                "journal_store_id": m["journal_id"],
                "epoch": m["epoch"],
                "journal_fence": m["journal_fence"],
                "phase": m["phase"],
            },
        )

    def _check_fence(self, fence: BackendFence, *, active: bool = False) -> None:
        fence = validate_contract(BackendFence, fence)
        if self._fence() != fence or (active and fence.phase != "ACTIVE"):
            raise ForbiddenError()

    @staticmethod
    def _json(row: sqlite3.Row, limit: int = 65_536) -> object:
        body = row["body"]
        if (
            not isinstance(body, str)
            or len(body.encode()) > limit
            or sha256(body.encode()).hexdigest() != row["checksum"]
        ):
            raise VerificationFailedError()
        try:
            return parse_json(body)
        except (ValueError, RecursionError):
            raise VerificationFailedError() from None

    def _decode(self, row: sqlite3.Row | None, *, dependency: bool = False) -> BackendRecord:
        if row is None:
            raise VerificationFailedError()
        try:
            r = BackendRecord.model_validate(self._json(row))
            b = r.binding
            o = b.ownership
            if (
                row["effect_id"],
                row["lease_id"],
                row["effect"],
                row["service_id"],
                row["tenant_id"],
                row["execution_id"],
            ) != (b.effect_id, o.lease_id, b.effect, o.service_id, o.tenant_id, o.execution_id):
                raise VerificationFailedError()
            m = self._meta()
            e = self._connection.execute(
                "SELECT * FROM backend_epochs WHERE epoch=?", (r.issued_epoch,)
            ).fetchone()
            if (
                r.backend_id != self._backend_id
                or b.session.store_id != self._journal_id
                or e is None
                or b.session.fence > e["journal_fence"]
            ):
                raise VerificationFailedError()
            if r.state != "ABORTED" and (
                e["phase"] != "ACTIVE" or b.session.fence != e["journal_fence"]
            ):
                raise VerificationFailedError()
            if r.state in {"REGISTERED", "IN_FLIGHT"} and (
                r.issued_epoch != m["epoch"] or m["phase"] != "ACTIVE"
            ):
                raise VerificationFailedError()
            events = self._connection.execute(
                "SELECT * FROM backend_events WHERE effect_id=? ORDER BY revision LIMIT 4",
                (b.effect_id,),
            ).fetchall()
            if len(events) != r.revision:
                raise VerificationFailedError()
            previous: BackendRecord | None = None
            for revision, event in enumerate(events, 1):
                entry = BackendRecord.model_validate(self._json(event))
                if entry.revision != revision or event["revision"] != revision:
                    raise VerificationFailedError()
                if previous is None:
                    if entry.state not in {"REGISTERED", "ABORTED"}:
                        raise VerificationFailedError()
                else:
                    validate_backend_transition(previous, entry)
                previous = entry
            if previous != r:
                raise VerificationFailedError()
            proof = self._connection.execute(
                "SELECT * FROM backend_outcomes WHERE effect_id=?", (b.effect_id,)
            ).fetchone()
            receipt = (
                None if proof is None else FakeEffectReceipt.model_validate(self._json(proof, 8192))
            )
            if receipt != r.receipt:
                raise VerificationFailedError()
            if r.state == "APPLIED" and b.effect == "START" and not dependency:
                self._create_dependency(r)
            return r
        except (ValueError, RecursionError):
            raise VerificationFailedError() from None

    def _create_dependency(self, r: BackendRecord) -> BackendRecord:
        b = r.binding
        row = self._connection.execute(
            "SELECT * FROM backend_commands WHERE lease_id=? AND effect='CREATE'",
            (b.ownership.lease_id,),
        ).fetchone()
        created = self._decode(row, dependency=True)
        if (
            created.state != "APPLIED"
            or created.receipt is None
            or created.receipt.resource_id != b.ownership.resource_id
            or created.issued_epoch != r.issued_epoch
            or created.binding.session != b.session
            or not ownership_origin_matches(created.binding.ownership, b.ownership)
        ):
            raise VerificationFailedError()
        return created

    def _validate_all(self) -> None:
        self._meta()
        for row in self._connection.execute("SELECT * FROM backend_commands").fetchall():
            self._decode(row)

    def _record(self, effect_id: str) -> BackendRecord:
        return self._decode(
            self._connection.execute(
                "SELECT * FROM backend_commands WHERE effect_id=?", (effect_id,)
            ).fetchone()
        )

    def _write(self, after: BackendRecord, before: BackendRecord | None = None) -> BackendRecord:
        if before is not None:
            validate_backend_transition(before, after)
        raw = canonical_json(after.model_dump(mode="json"))
        if len(raw.encode()) > 65_536:
            raise BudgetExceededError()
        checksum = sha256(raw.encode()).hexdigest()
        if before is None:
            if (
                self._connection.execute("SELECT count(*) FROM backend_commands").fetchone()[0]
                >= self._config.max_commands
            ):
                raise BudgetExceededError()
            b, o = after.binding, after.binding.ownership
            self._connection.execute(
                "INSERT INTO backend_commands VALUES(?,?,?,?,?,?,?,?)",
                (
                    b.effect_id,
                    o.lease_id,
                    b.effect,
                    o.service_id,
                    o.tenant_id,
                    o.execution_id,
                    raw,
                    checksum,
                ),
            )
        elif (
            self._connection.execute(
                "UPDATE backend_commands SET body=?,checksum=? WHERE effect_id=? AND body=?",
                (
                    raw,
                    checksum,
                    after.binding.effect_id,
                    canonical_json(before.model_dump(mode="json")),
                ),
            ).rowcount
            != 1
        ):
            raise VerificationFailedError()
        self._connection.execute(
            "INSERT INTO backend_events VALUES(?,?,?,?)",
            (after.binding.effect_id, after.revision, raw, checksum),
        )
        return after

    def _move(
        self,
        before: BackendRecord,
        state: Literal["IN_FLIGHT", "APPLIED", "ABORTED"],
        receipt: FakeEffectReceipt | None = None,
    ) -> BackendRecord:
        after = BackendRecord.model_validate(
            before.model_dump()
            | {"state": state, "revision": before.revision + 1, "receipt": receipt}
        )
        return self._write(after, before)

    @staticmethod
    def _check(check: Callable[[], object]) -> None:
        if not callable(check) or check() is not None:
            raise ForbiddenError()

    def _released_fence(self, expected: BackendFence) -> BackendFence:
        with self._transaction():
            self._check_fence(expected)
            self._validate_all()
        self._publication_fence(expected)
        return expected

    def _publication_fence(self, expected: BackendFence) -> None:
        # Check after the final read-back COMMIT without opening another transaction.
        if self._poisoned:
            raise ProviderUnavailableError()
        try:
            self._check_fence(expected)
        except sqlite3.Error:
            raise ProviderUnavailableError() from None

    def _released_observation(
        self,
        credential: SecretStr,
        fence: BackendFence,
        lease: RuntimeLease,
        observation: BackendObservation,
        scope: BridgeScope,
    ) -> BackendObservation:
        # Models constructed in a transaction are not yet committed/current replies.
        with self._transaction():
            self._check_fence(fence)
            row = self._connection.execute(
                "SELECT * FROM backend_commands WHERE lease_id=? AND effect=?",
                (lease.lease_id, observation.effect),
            ).fetchone()
            current = None if row is None else self._decode(row)
            if current != observation.record:
                raise VerificationFailedError()
        self._publication_fence(fence)
        # Recheck authority after read-back COMMIT without consulting a journal.
        if current is None:
            self._authority.identity(credential, scope)
        else:
            self._authority.authorize(credential, scope, current.binding.ownership, lease)
        return observation

    def quiesce(self) -> BackendFence:
        """Trusted bootstrap only: fence backend BEFORE claiming ownership takeover."""
        with self._transaction() as con:
            self._validate_all()
            m = self._meta()
            if m["epoch"] >= self._config.max_epochs:
                raise BudgetExceededError()
            for row in con.execute("SELECT * FROM backend_commands").fetchall():
                r = self._decode(row)
                if r.state in {"REGISTERED", "IN_FLIGHT"}:
                    self._move(r, "ABORTED")
            epoch = m["epoch"] + 1
            con.execute(
                "INSERT INTO backend_epochs VALUES(?,?,?)", (epoch, m["journal_fence"], "SEALED")
            )
            con.execute("UPDATE backend_meta SET epoch=?,phase='SEALED' WHERE id=1", (epoch,))
            result = self._fence()
        return self._released_fence(result)

    def activate(self, fence: BackendFence, session: JournalSession) -> BackendFence:
        session = validate_contract(JournalSession, session)
        with self._transaction() as con:
            self._check_fence(fence)
            self._validate_all()
            if (
                fence.phase != "SEALED"
                or session.store_id != self._journal_id
                or session.fence < fence.journal_fence
            ):
                raise ForbiddenError()
            con.execute(
                "UPDATE backend_epochs SET journal_fence=?,phase='ACTIVE' WHERE epoch=?",
                (session.fence, fence.epoch),
            )
            con.execute(
                "UPDATE backend_meta SET journal_fence=?,phase='ACTIVE' WHERE id=1",
                (session.fence,),
            )
            result = self._fence()
        return self._released_fence(result)

    def register(
        self,
        credential: SecretStr,
        fence: BackendFence,
        lease: RuntimeLease,
        admission: EffectAdmission,
        check: AuthorityCheck,
    ) -> BackendRecord:
        admission = validate_contract(EffectAdmission, admission)
        self._authority.authorize(credential, "launcher:run", admission.ownership, lease)
        with self._transaction():
            self._check_fence(fence, active=True)
            if admission.state != "DISPATCHING" or admission.session != JournalSession(
                store_id=fence.journal_store_id, fence=fence.journal_fence
            ):
                raise VerificationFailedError()
            self._check(check)
            self._authority.authorize(credential, "launcher:run", admission.ownership, lease)
            self._check(check)
            ticket = self._write(
                BackendRecord(
                    backend_id=self._backend_id,
                    issued_epoch=fence.epoch,
                    binding=effect_binding(admission),
                    state="REGISTERED",
                    revision=1,
                )
            )
        self._released_observation(
            credential,
            fence,
            lease,
            BackendObservation(
                fence=fence,
                lease_id=lease.lease_id,
                effect=admission.effect,
                state=ticket.state,
                record=ticket,
            ),
            "launcher:run",
        )
        self._check(check)
        return ticket

    async def apply(
        self,
        credential: SecretStr,
        fence: BackendFence,
        lease: RuntimeLease,
        ticket: BackendRecord,
        check: AuthorityCheck,
    ) -> BackendObservation:
        ticket = validate_contract(BackendRecord, ticket)
        begun: BackendRecord | None = None
        try:
            self._authority.authorize(credential, "launcher:run", ticket.binding.ownership, lease)
            with self._transaction():
                self._check_fence(fence, active=True)
                if (
                    ticket.issued_epoch != fence.epoch
                    or ticket.state != "REGISTERED"
                    or self._record(ticket.binding.effect_id) != ticket
                ):
                    raise VerificationFailedError()
                self._check(check)
                self._authority.authorize(
                    credential, "launcher:run", ticket.binding.ownership, lease
                )
                self._check(check)
                begun = self._move(ticket, "IN_FLIGHT")
            await asyncio.sleep(0)
            with self._transaction() as con:
                self._check_fence(fence, active=True)
                if self._record(ticket.binding.effect_id) != begun:
                    raise VerificationFailedError()
                self._check(check)
                self._authority.authorize(
                    credential, "launcher:run", ticket.binding.ownership, lease
                )
                self._check(check)
                b, o = ticket.binding, ticket.binding.ownership
                resource_id = uuid4().hex
                if b.effect == "START":
                    created = self._create_dependency(begun)
                    if created.receipt is None:
                        raise VerificationFailedError()
                    resource_id = created.receipt.resource_id
                receipt = FakeEffectReceipt(
                    effect_id=b.effect_id,
                    effect=b.effect,
                    store_id=b.session.store_id,
                    lease_id=o.lease_id,
                    runtime_instance_id=o.runtime_instance_id,
                    plan_checksum=o.plan_checksum,
                    writer_fence=b.session.fence,
                    ownership_revision=o.revision,
                    resource_id=resource_id,
                )
                raw = canonical_json(receipt.model_dump(mode="json"))
                con.execute(
                    "INSERT INTO backend_outcomes VALUES(?,?,?)",
                    (b.effect_id, raw, sha256(raw.encode()).hexdigest()),
                )
                applied = self._move(begun, "APPLIED", receipt)
                observation = BackendObservation(
                    fence=fence,
                    lease_id=o.lease_id,
                    effect=b.effect,
                    state="APPLIED",
                    record=applied,
                )
            result = self._released_observation(
                credential, fence, lease, observation, "launcher:run"
            )
            self._check(check)
            return result
        except BaseException:
            if begun is not None:
                try:
                    with self._transaction():
                        current = self._record(begun.binding.effect_id)
                        if current == begun:
                            self._move(current, "ABORTED")
                except Exception:
                    pass
            raise

    def lookup(
        self,
        credential: SecretStr,
        fence: BackendFence,
        lease: RuntimeLease,
        effect: EffectKind,
        scope: BridgeScope = "launcher:cleanup",
    ) -> BackendObservation:
        self._authority.identity(credential, scope)
        lease = validate_contract(RuntimeLease, lease)
        if not isinstance(effect, str) or effect not in {"CREATE", "START"}:
            raise InvalidInputError()
        with self._transaction():
            self._check_fence(fence)
            row = self._connection.execute(
                "SELECT * FROM backend_commands WHERE lease_id=? AND effect=?",
                (lease.lease_id, effect),
            ).fetchone()
            if row is None:
                result = BackendObservation(
                    fence=fence, lease_id=lease.lease_id, effect=effect, state="UNKNOWN"
                )
            else:
                r = self._decode(row)
                self._authority.authorize(credential, scope, r.binding.ownership, lease)
                result = BackendObservation(
                    fence=fence, lease_id=lease.lease_id, effect=effect, state=r.state, record=r
                )
        return self._released_observation(credential, fence, lease, result, scope)

    def close_effect(
        self,
        credential: SecretStr,
        fence: BackendFence,
        lease: RuntimeLease,
        admission: EffectAdmission,
    ) -> BackendObservation:
        admission = validate_contract(EffectAdmission, admission)
        b = effect_binding(admission)
        self._authority.authorize(credential, "launcher:cleanup", b.ownership, lease)
        with self._transaction():
            self._check_fence(fence)
            if b.session.store_id != self._journal_id or b.session.fence > fence.journal_fence:
                raise ForbiddenError()
            row = self._connection.execute(
                "SELECT * FROM backend_commands WHERE lease_id=? AND effect=?",
                (lease.lease_id, b.effect),
            ).fetchone()
            self._authority.authorize(credential, "launcher:cleanup", b.ownership, lease)
            if row is None:
                if admission.state in {"APPLIED", "ABORTED"}:
                    raise VerificationFailedError()
                r = self._write(
                    BackendRecord(
                        backend_id=self._backend_id,
                        issued_epoch=fence.epoch,
                        binding=b,
                        state="ABORTED",
                        revision=1,
                    )
                )
            else:
                r = self._decode(row)
                if r.binding != b:
                    raise VerificationFailedError()
                if admission.state in {"APPLIED", "ABORTED"} and (
                    r.state != admission.state or r.receipt != admission.outcome
                ):
                    raise VerificationFailedError()
                if r.state in {"REGISTERED", "IN_FLIGHT"}:
                    r = self._move(r, "ABORTED")
            result = BackendObservation(
                fence=fence, lease_id=lease.lease_id, effect=b.effect, state=r.state, record=r
            )
        return self._released_observation(credential, fence, lease, result, "launcher:cleanup")
