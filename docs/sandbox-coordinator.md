# P4-11 local interprocess fake-backend bootstrap coordinator

P4-11 addresses the local coordinator gate identified by
[P4-09](sandbox-independent-backend.md) and [P4-10](sandbox-independent-recovery.md).
Its scope was selected explicitly: interprocess coordination for the fake backend,
without daemon connections or submitted code execution. It adds no real runtime,
public listener, production authentication or distributed lease service.

## Ownership of the three files

| Store | Authority | What it does not grant |
| --- | --- | --- |
| A: independent ownership journal | Ownership/admission and cached acknowledgement | Backend effects or independent absence evidence |
| B: independent fake backend | Native epoch, attempts, outcomes and tombstones | Journal ownership or service authentication |
| C: bootstrap coordinator | One local SQLite writer mutex across the bootstrap sequence; retained coordinator/backend/journal pins | Run/cleanup rights, effect admission, backend outcomes or a TTL lease |

[The coordinator](../apps/adapters/sandbox_coordinator_sqlite.py) and its
[composition](../apps/sandbox_independent_effects.py) stay in apps. No concrete
storage enters aegis. Backend and journal expose read-only ID properties for
composition binding; domain ports, backend/journal schemas and wire versions are
unchanged. C never attaches A/B; B still never opens A or C for effect/lookup calls.

## Provisioning and bootstrap

Create C explicitly with `create=True` on an exclusive new path; retain its
`coordinator_id` outside that file. Reopen requires `expected_coordinator_id`,
`backend_id` and `journal_store_id`. Missing, wrong, corrupt or partially initialized
files are refused, never auto-created/migrated/repaired. Schema version is
`synthetic-bootstrap-coordinator-v1`; only one bounded metadata row is stored.
No credentials, lease tokens, user code, raw data, ownership records or outcomes
are written to C.

All participating local processes must use **the same retained file C and pins**.
Each thread/process opens its own connection. Mixing a different C, the legacy
uncoordinated composition or direct trusted takeover calls defeats this guarantee;
deployment configuration must prevent that. No automatic leader discovery or
enforcement against privileged callers is supplied.

```mermaid
flowchart LR
    Pins[Validate config and A/B/C pins] --> Lock[Acquire C: BEGIN IMMEDIATE]
    Lock --> Quiet[Quiesce B and verify reply]
    Quiet --> Claim[Claim ownership A]
    Claim --> Active[Activate exact B fence and A session]
    Active --> Unlock[Verify C and release via ROLLBACK]
    Unlock --> Reply[Publish composition]
```

The open transaction on C holds the local SQLite writer lock throughout B→A→B.
Checkpoints before/after the bootstrap steps require the same live transaction,
pins and observed file identity. The transaction is never committed to "renew"
the mutex. Normal release rolls back C's read-only transaction; this does **not**
roll back previously committed A/B facts.

`wait_ms` is a strict integer 0–1000, default 100. Busy/unavailable acquisition
returns a safe `ProviderUnavailableError` without calling quiesce or claim.
There is no spin/retry loop or TTL expiry/lease theft: a paused process retains
the lock until release/connection/process exit. Bootstrap is synchronous; the
wait bound concerns lock acquisition, not an end-to-end bootstrap deadline or
cancellation of a blocked SQLite call. It is not wired to an API/event loop.

`compose_independent_effects(..., coordinator=...)` explicitly selects the
coordinated SQLite reference. Omitting it retains the P4-09 single-process mutex
for legacy offline callers only. No automatic fallback occurs when an explicitly
configured coordinator fails. The standalone smoke now provisions/reopens C and
reports `bootstrap_coordination="sqlite-local-interprocess"`:

```powershell
uv run python -m apps.sandbox_independent_effects
uv run pytest -q tests/integration/test_sandbox_coordinator.py
```

## Failure and recovery decisions

| Window | Decision / retained facts |
| --- | --- |
| Busy/missing/wrong pin/corrupt C or invalid config | Refuse before bootstrap side effects; no weaker-lock fallback |
| Lost acquisition acknowledgement | If BEGIN may have acquired a writer transaction, retire/close that handle; no leaked lock or bootstrap mutation |
| Failure/cancellation before quiesce | Release C; A/B unchanged |
| After quiesce, before ownership claim | B remains SEALED at its advanced epoch; A has not advanced |
| After claim, before activation | A keeps its new fence/quarantine; B remains SEALED |
| Lost C transaction after any step | Reject before later steps or composition publication; retain A/B evidence |
| Activation completed but C release fails or its acknowledgement is lost | Suppress composition return; B may already be ACTIVE; retire handle and explicitly reopen/pin C, then run a new complete backend-first bootstrap |
| Body cancellation plus release failure | Preserve cancellation; retire failed coordinator connection |
| Process exits while holding C | Local OS/SQLite locking permits a new holder; new bootstrap quiesces B before claiming A, never resumes an old token or replays an effect |
| Coordinator/journal unavailable after bootstrap | Independent backend lookup remains available with current backend fence and fresh service authority; C grants no access |

Inherited process handles and reentrant holds are refused. Closing a held handle
through the public API is refused. Ambiguous release/storage failures do not
manufacture rollback/absence or overwrite backend facts. Recovery requires an
explicit pinned reopen; an already retired instance cannot be reused.

## Evidence and acceptance limits

Baseline `789b8b3`: 2,547 tests. Full local suite: **2,589 tests passed**;
Ruff lint/format and strict mypy (107 source files) pass. The new
[regression file](../tests/integration/test_sandbox_coordinator.py) adds **42 cases**:
provisioning/pins/budgets/corruption; takeover/source independence; three bootstrap
failure/cancellation and lost-lock boundaries; acquisition/release faults; process
identity/reentrancy; mandatory run authority; and three spawned-process cases.

The process tests use fixed trusted metadata helpers, local SQLite and bounded pipe
handshakes. They cover a child holding C versus a parent contender, normal/abrupt
helper exit, and a real child bootstrap paused after quiesce while a competing
parent cannot advance B/A. These are not submitted sandbox programs or evidence
of actual runner/process-tree cleanup, power-loss durability or sandbox recovery.
Local checks on this host do not establish results on other OS/filesystems or CI.

The mutex assumes trusted, consistently configured local storage with SQLite file
locking. Network filesystems, multiple hosts, replaced/deleted lock files, hostile
storage, coherent rollback and privileged bypass are not accepted. Observed file
identity checks are defensive consistency checks, not tamper-proof file binding.
After release another coordinator can immediately take over: a returned fence is
not a permanent leadership lease, and backend operations still verify its currency.

Only local interprocess bootstrap serialization for this synthetic reference is
accepted. No transaction spans A/B/C/auth, no distributed exactly-once or production
coordinator lease is implemented. Real backend/auth, runner/isolation/artifacts,
actual crash/restore and full supervisor integration remain open. The profile and
all 18 NOT_RUN isolation scenarios are unchanged. No Docker or submitted code was
run; full Phase 4/FR-05/S05/G3 and E2E-06/AT-06 remain NOT ACCEPTED. Live BNPL/auth/
read-only credentials and Ollama gates are unchanged. See
[ADR 0011](adr/0011-local-bootstrap-coordinator.md), [test plan](test-plan.md) and
[Phase 4 matrix](phase-four-acceptance.md).
