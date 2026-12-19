# P4-09 independent fake backend fencing and outcome lookup

P4-11 supplies an [optional local interprocess coordinator](sandbox-coordinator.md)
for the fake composition; the smoke now uses it. P4-09 counts below are historical.
Omitting `coordinator=` retains the legacy single-process path. No distributed
coordinator lease or real backend execution is added.

P4-10 adds a [failure/recovery review](sandbox-independent-recovery.md) and
[ADR 0010](adr/0010-independent-backend-recovery-review.md). Counts below remain
P4-09 evidence. Current replies require post-COMMIT native read-back/fence and fresh
authorization; activation validates persisted evidence. Recovery checks terminal
backend facts without closing/recreating them from terminal journal assertions.
The backend also enforces this restriction on direct close calls; pending cleanup
semantics remain available. No schema, capacity or execution capability changes.

P4-09 adds a **two-file synthetic reference**. The backend owns its own durable
epoch, command attempts, execution tombstones and outcome lookup. It never opens
the ownership journal. The journal stores admission/acknowledgement and cached
evidence, not the backend effect. No Docker, submitted code, runner, listener or
live transport is introduced. Execution remains disabled.

```powershell
uv run python -m apps.sandbox_independent_effects
uv run pytest -q tests/contracts/test_sandbox_backend_contracts.py tests/integration/test_sandbox_independent_backend.py
```

The smoke loses a fake CREATE reply, closes the journal, obtains APPLIED directly
from the backend, then reopens both pinned stores and reconciles the journal.
Ownership stays QUARANTINED. Output reports independent lookup with journal closed,
backend epoch advanced, execution disabled, no daemon/code execution and isolation
NOT_RUN. `real_backend_fencing` and `production_auth` remain NOT_IMPLEMENTED.

## Authority and module boundaries

[Core backend contracts](../aegis/core/sandbox_backend.py) define BackendFence,
BackendRecord, BackendObservation and the independent journal/backend ports.
[The domain consumer](../aegis/sandbox/independent_effects.py) coordinates these ports;
[backend authority](../aegis/sandbox/backend_authority.py) checks mandatory synthetic
service authentication, current policy, validity interval, owner and original
lease/token without accessing a journal. No concrete infrastructure enters aegis.

Apps provide the [backend SQLite store](../apps/adapters/sandbox_backend_sqlite.py),
[admission/acknowledgement store](../apps/adapters/sandbox_independent_journal.py)
and [explicit composition](../apps/sandbox_independent_effects.py). The backend
constructor accepts only its own file, pinned backend/journal IDs and mandatory
auth/policy/clock ports. No ownership connection, path, ATTACH or cross-file FK is
used. Authenticator/policy are application-owned mock ports, not client claims or
production workload authentication.

```mermaid
flowchart LR
    App[Explicit fake composition] --> Quiet[Backend quiesce]
    Quiet --> Claim[Ownership takeover]
    Claim --> Activate[Backend activate exact session]
    App --> Consumer[Independent fake consumer]
    Consumer --> Journal[File A: ownership / admission / acknowledgement cache]
    Consumer --> Backend[Independent backend port / fresh service authority]
    Backend --> Store[File B: own epoch / attempts / outcomes / tombstones]
    Lookup[Credential + original lease + current backend fence] --> Backend
```

Backend IDs, backend epochs and ownership writer fences have distinct fields and
meanings. A backend epoch is advanced and verified by file B, not inferred from a
caller-supplied journal number. The highest activated ownership fence is retained
at the backend; activation of an older restored journal session is refused.
Bootstrap calls are trusted composition authority, not public client endpoints.
Production needs authenticated coordinator/session assertions; this fake does not
verify an external journal service or provide an execution capability.

## Backend-first takeover

1. Validate consumer configuration, then quiesce the backend. Atomically advance
   its epoch, enter SEALED and close every REGISTERED/IN_FLIGHT attempt as ABORTED.
   Applied facts remain immutable. If this fails, do not claim ownership takeover.
2. Claim the ownership journal session, quarantining unresolved ownership as before.
3. Activate the exact SEALED backend fence with the pinned journal session.
   Stale activation tokens and lower journal fences are refused. A crash before
   activation leaves the backend SEALED and unable to apply.

The original composition serializes this sequence within one process, including two
threads using separate SQLite handles. P4-11 adds an explicit coordinator for local
processes sharing the same retained file C/pins. The path without that coordinator
is still single-process only; distributed coordinator leases remain open.
No atomic transaction spans these files. A journal-only
mutation is not an implicit backend notification; all integrated takeover/seal
paths must notify/quiesce the backend first. Already accepted backend work can
finish while the journal is unavailable if it has not been fenced. This is why
outcomes are looked up independently instead of replaying requests.

## Registration, attempt and lookup

The journal persists one admission and DISPATCHING before backend registration.
Registration binds the exact issued identity, current backend epoch and activated
journal session. The binding is a normalized immutable projection of EffectAdmission;
its ADMITTED tag is not a claim about the journal's current progress.

The backend has its own REGISTERED→IN_FLIGHT→APPLIED/ABORTED history. IN_FLIGHT is
committed before the async scheduling point. At fake mutation it checks its live
epoch/phase, exact accepted attempt, fresh run authority and cancellation/deadline
guard, including after synchronous authority checks. A START requires the same
backend epoch, journal session, lease/origin and exact APPLIED CREATE resource.
Restart does not implicitly adopt an old resource for new execution.

The fake effect and APPLIED record commit together in file B. Each command can be
applied once; repeated register/apply requests are refused, never retried. A unique
`(tenant, execution, effect)` tombstone also blocks a new effect ID/lease/consumer
or replacement service from repeating that execution. Service remains an ownership
authorization field, not a way to bypass the execution key. Different tenants may
have the same execution ID. No command or outcome is evicted.

Lookup validates current synthetic service identity, requested run/cleanup scope,
policy version, stored owner and original lease token. It works with the journal
closed/corrupt and after backend-only reopen/quiescence. Run-only credentials may
verify their run result; cleanup-only owner credentials may recover existing facts
after run-grant revocation. Missing/revoked/expired/foreign credentials or a wrong
token cannot access registered facts. No credential/token is reconstructed.

| Backend observation | Meaning |
| --- | --- |
| UNKNOWN | No registered record; never evidence of absence and never sufficient for journal ABORTED |
| REGISTERED / IN_FLIGHT | An owned attempt exists; effect is unresolved for journal reconciliation |
| APPLIED | Immutable synthetic effect receipt exists in the backend's own store |
| ABORTED | Backend has durably closed this attempt/tombstone; later fake apply is ineligible |

Owner-authorized `close_effect` atomically closes an unapplied attempt, or creates
a closed tombstone for an admission not registered before interruption. It returns
the existing APPLIED fact if the fake effect already happened. Lack of capacity,
unavailable storage or failed authentication is an error, not an absence proof.
After an accepted IN_FLIGHT attempt fails/cancels, the backend also makes a bounded
internal failure-accounting attempt; full binding is retained and applied facts
are never overwritten. Public callers gain no anonymous cleanup permission.

## Journal acknowledgement and divergence

`sandbox-independent-effects-v1` is an explicit new-file journal extension pinned
to the backend ID. It reuses ownership/history validation and finite admission
bounds. Its legacy-shaped receipt table contains **copies** accompanying backend
acknowledgements. Legacy co-located apply/complete/recover methods are refused;
local abandon preserves ADMITTED or marks UNKNOWN instead of inferring ABORTED.
P4-07/08 co-located references remain separate and unchanged in meaning.

The consumer compares the independent apply reply with a fresh backend lookup,
persists acknowledgement plus evidence/event atomically in file A, reads it back
exactly, and queries the backend again before publication. Recovery requires both
fresh owner cleanup authority and the original lease/token, closes/looks up the
backend first, then acknowledges and reads both stores again. Terminal outcomes
remain immutable and repeated recovery is fact-only. No effect is sent again.

Journal cache cannot substitute for backend lookup when B is missing/corrupt/down.
Contradictory terminal cache/backend facts fail closed. If restored local admission
history precedes an already applied backend command, recovery refuses to invent
missing dispatch history; independent lookup still exposes the owned backend fact.
Missing journal authority is not silently recreated or imported. This task does
not implement authenticated restore, resource adoption, unquarantine or resume.

## Storage bounds and tested failures

The backend defaults to 64 command tombstones and 32 epochs; ceilings are 256 and
128. There are at most three snapshots/events per command and one APPLIED outcome.
Bodies are bounded to 64 KiB; receipts to 8 KiB. Epoch capacity failure prevents
new takeover; it does not claim an old ACTIVE fence was closed. Operational
retention/archival and cross-process coordination remain separate work.

Both files use explicit creation/reopen pins, fixed/bound SQL, DELETE journal,
foreign keys and synchronous EXTRA. Missing/foreign files are not recreated,
migrated or silently rebound. Unknown COMMIT acknowledgement or failed rollback
retires that connection until explicit pinned reopen. This is local reference
behavior, not power-loss/fsync/disk-quota acceptance. Stored checksums/history
detect tested corruption, not coherent whole-store rollback or hostile rewriting.
No code/input bodies, raw ownership tokens or service credentials are persisted.
Internal normalized bindings contain digests; observations are not public wire DTOs.

Baseline `fcbf508`: 2,425 tests. P4-09 adds **78 cases**: independent lookup under
journal failure, stale epochs/activation, five interruption windows, lost replies
and commit acknowledgements, in-flight revoke/cancel/quiesce, scope/token checks,
stable execution deduplication, cache/backend conflict, capacities and local
concurrent bootstrap. Three implementation gaps (service-key replay and final
synchronous deadline guards) were reproduced before their respective fixes.
Full local evidence: **2,503 tests pass**, Ruff lint/format and strict mypy
(106 source files) pass. No benchmark, coverage or remote CI result is implied.

No Docker command, daemon connection, submitted-code execution or actual process
crash was performed. The profile and 18 NOT_RUN isolation scenarios, RPC v2,
runner frame and receipt-only bridge wire remain unchanged. Full Phase 4/FR-05/
S05/G3 and E2E-06/AT-06 are NOT ACCEPTED. Production authentication, independently
deployed real backend controls/outcomes, multi-process coordinator, actual crash/
restore, runner/isolation/artifacts and full supervisor restart remain open. Live
BNPL/schema/auth/SELECT-only credentials and Ollama gates remain unchanged.
See [test plan](test-plan.md), [Phase 4 matrix](phase-four-acceptance.md) and
[ADR 0009](adr/0009-independent-fake-backend.md).
