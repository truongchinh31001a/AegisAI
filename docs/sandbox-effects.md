# P4-07 durable admission, outcome tracking and fake backend fencing

P4-07 implements a **local durable synthetic-effect reference**. It admits each
CREATE/START once, persists dispatch/outcome history and fences the fake backend
at its metadata mutation. No submitted code, container, daemon, real resource or
network effect exists. Execution stays disabled. P4-06 wire/review contracts remain
unchanged: no dispatch/consume/adopt/recovery mutation endpoint was added.

P4-08 adds a [failure/recovery review](sandbox-effects-review.md): exact durable
terminal read-back, pending-cancel/deadline publication guards and historical
ownership/CREATE/START coherence. P4-07 evidence counts below remain historical.
P4-09 adds a separate [independent fake backend reference](sandbox-independent-backend.md)
with a new journal extension; it does not silently migrate this co-located reference.

```powershell
uv run python -m apps.sandbox_effects_smoke
uv run pytest -q tests/contracts/test_sandbox_effect_contracts.py tests/integration/test_sandbox_effects.py
```

The smoke uses ephemeral synthetic credentials and a temporary SQLite file. It
injects a lost reply after one fake CREATE, closes/reopens with the retained store
ID, takes a new fenced session and recovers APPLIED from persisted fake evidence.
Ownership stays QUARANTINED; replay is blocked. Output reports synthetic-only,
execution disabled, real_backend_fencing/production_auth NOT_IMPLEMENTED,
daemon_connected/code_executed false and isolation NOT_RUN.

## Boundaries and persistence

[Core contracts](../aegis/core/sandbox_effects.py) define EffectAdmission,
FakeEffectReceipt, state transitions and journal/backend ports. The
[domain consumer](../aegis/sandbox/effects.py) uses mandatory bridge authorization
and these ports. It imports no concrete storage, application or runtime client.
The [SQLite extension and fake backend](../apps/adapters/sandbox_effects_sqlite.py)
live in apps; [the smoke](../apps/sandbox_effects_smoke.py) is an explicit composition
root. No API/worker/supervisor or real task-budget integration is added.

`SQLiteFakeEffectJournal` creates an explicit **new** ownership file plus extension
`sandbox-fake-effects-v1`. Reopen requires the externally retained store ID and
matching extension/configuration. A legacy ownership-only file is refused; no
automatic migration, repair, reset, cap expansion, eviction or adoption occurs.
Existing ownership-record-v1 and the original SQLiteOwnershipJournal behavior are
preserved. An extension-validation hook runs inside the ownership takeover
transaction, before changing its fence or quarantining ownership.

| Persisted data | Purpose / bounds |
| --- | --- |
| effect_admissions | Server-minted effect ID; unique `(lease_id, effect)` for the lifetime of the file; consumer ID, issued session and exact pending ownership snapshot |
| effect_events | Full validated admission snapshots, atomically appended with each transition; revisions 1–4, no terminal reopen |
| fake_effect_receipts | At most one immutable receipt per effect; the fake mutation itself, with issued fence/ownership revision/runtime/plan/resource binding |
| effect_meta | Version, pinned store identity and immutable derived capacity |

There are at most two admissions per ownership record: CREATE and START. With
default 32 ownership records this is 64 admissions, 256 effect events and 64 fake
receipts; configured ceilings are 256/1024/256. Admission/event bodies are capped
at 64 KiB and receipt decoding at 8 KiB. No terminal record is evicted to permit a
repeat action. Existing ownership/audit capacity can still block progress; there
is no retention/archival/operator repair service.

Failure accounting also compares the full immutable admission snapshot, including
owner/execution, consumer and issued session, before closing it. A misbound ID in a
journal reply cannot abort another execution's admission. This case was reproduced
during P4-07 implementation and is retained as a regression.

Only metadata/hashes and synthetic receipts are stored. Raw service credentials,
ownership tokens, code and input bodies are absent. The internal ownership snapshot
does contain its token digest; admissions/events are not wire-safe public objects.
Canonical checksums, FK/origin/index/history coherence detect tested inconsistencies,
not an attacker able to rewrite all database authority/evidence. Production audit,
file ACLs, vault/pin retention, backup/restore and tamper resistance remain open.

## Admission and outcome semantics

```mermaid
stateDiagram-v2
    [*] --> ADMITTED: unique durable admission
    ADMITTED --> DISPATCHING: durable single-attempt marker
    ADMITTED --> ABORTED: no attempt / recovery closes admission
    DISPATCHING --> APPLIED: matching persisted fake receipt
    DISPATCHING --> UNKNOWN: cancel / timeout / ambiguous reply
    DISPATCHING --> ABORTED: scoped recovery closes absent fake effect
    UNKNOWN --> APPLIED: scoped lookup finds fake receipt
    UNKNOWN --> ABORTED: scoped lookup closes absent fake effect
    APPLIED --> [*]
    ABORTED --> [*]
```

`FakeEffectConsumer.consume` reviews the current bridge intent, admits it, reviews
again, commits DISPATCHING and invokes the synthetic backend once. The journal
checks the exact ownership snapshot/session and current callback authority inside
admission/begin transactions. Admission and every later state update commit with
their audit event. Unique lease/effect tombstones reject competing consumers,
repeat calls, new consumer IDs and attempts to reuse a completed obligation.

The fake backend yields once, then checks the live store/session fence, exact
DISPATCHING admission, pending ownership/revision/seal, absence of a prior fake
receipt and fresh service/tenant/run-plan authority. These checks and the fake
receipt insert share one SQLite transaction, without an await between the final
gate and fake mutation. A START additionally needs the matching APPLIED fake CREATE
and its exact resource ID. It cannot start an arbitrary resource supplied by a mock
observer. There is no executable payload, dispatch switch or real backend adapter.

This gate is enforced by the **fake backend**, not just a consumer-side cached
review. A takeover from another SQLite connection advances the same authority and
quarantines ownership; delayed old consumers cannot apply. Cancel/recovery changes
the admission so a delayed fake apply cannot pass even within the same epoch.
The authority callbacks and direct journal handle are trusted application ports,
not a public authentication interface. No client may select a permissive callback.

Backend receipt commit and consumer outcome acknowledgement are deliberately
separate transactions. A lost acknowledgement can leave DISPATCHING/UNKNOWN with
a real persisted *synthetic* receipt. `complete_effect` accepts only that exact
stored receipt, not a shape-valid caller assertion. It may record a truthful fact
after run permission has been revoked; a final fresh authority check still denies
successful publication to that caller. APPLIED is a fake effect fact, not an
authentication grant, actual resource observation or ownership confirmation.
Bridge `confirm`/cleanup retain their separate existing checks.

## Failure and recovery decisions

| Window / failure | Durable state and recovery |
| --- | --- |
| Interrupted before dispatch marker | ADMITTED, no fake receipt; scoped recovery records ABORTED, preventing later dispatch |
| Interrupted after dispatch marker, before fake mutation | DISPATCHING; recovery atomically closes admission if no fake receipt, preventing late fake apply |
| Fake mutation committed, reply/ack lost | DISPATCHING/UNKNOWN plus immutable fake receipt; recovery records APPLIED, sends no effect |
| Outcome acknowledgement committed | APPLIED survives pinned reopen; repeated recovery returns the same terminal fact |
| Revoke/expiry/plan grant loss before fake mutation | Gate denies; ABORTED/UNKNOWN accounting remains, zero fake receipts |
| Revoke after fake mutation/outcome commit | Preserve applied fact; deny caller publication and future run; owner cleanup scope can still recover |
| Cancellation/timeout | Propagate cancellation / safe timeout; best-effort ADMITTED→ABORTED or DISPATCHING→UNKNOWN, never replay |
| Storage lost during cancellation | Preserve cancellation; pending durable state still blocks replay and requires explicit recovery |
| COMMIT ack uncertain / ROLLBACK fails | Retire connection; explicit pinned reopen, extension/audit validation and takeover required |
| Corrupt admission/history/receipt/meta/FK | Fail closed before takeover advances ownership fence; no invented clean/outcome |

`recover` requires the current authenticated same-owner cleanup scope **and the
original matching lease/token**. Authority is checked before lookup, inside its
transaction and before returning the result. Run grants may be revoked, but no
lost token is reconstructed and no foreign service/tenant may adopt an admission.
P4-06 token-free owner status remains read-only and cannot invoke this recovery.

Recovery obtains evidence from the journal's fake backend table rather than a
caller-supplied proof. With no receipt it atomically records ABORTED; that same
transaction makes a later fake apply ineligible. With a receipt it records APPLIED.
Terminal results are immutable/idempotent. Recovery never unseals ownership,
resends CREATE/START or deletes an effect. Takeover still quarantines unresolved
ownership; recovered APPLIED does not imply a real resource is running or clean.

The consumer's operation deadline defaults to 1 second (ceiling 5), covers async
backend waits and rechecks elapsed time before mutation/publication. Synchronous
SQLite cannot be forcibly interrupted; its per-operation busy timeout remains
0.1 seconds and failure accounting may add synchronous overhead. These are not
hard OS execution/kill guarantees. There is no automatic retry or durable resume.

## Evidence and open gates

Baseline `96d4f11`: 2,299 tests. P4-07 adds **88 cases** across contracts and local
integration: CREATE/START, competing/repeated consumers, four persisted interruption
windows, second-connection fencing, revoke/regrant/expiry/seal, timeout/cancel,
lost reply, commit/rollback/audit failures, forged outcomes/retargeted port replies,
foreign scope/store, corruption and the temporary-file smoke.

Crash tests close/reopen at modeled interruption points; they do not kill a process,
interrupt power, run a container or measure filesystem flush guarantees. Durability
and backend fencing here refer only to ordinary local SQLite persistence and its
co-located synthetic effect ledger. No distributed exactly-once or real backend
fence acceptance is claimed.

Production authentication/listener, independently durable backend fencing/outcome
lookup, actual orphan observation, source-ref/materialization rights at real use,
vault/adoption/restore, image/runner/artifacts and supervisor restart integration
remain NOT IMPLEMENTED/NOT ACCEPTED. All 18 isolation scenarios and profile stay
unchanged and NOT_RUN. Full Phase 4/FR-05/S05/G3, E2E-06/AT-06 and live BNPL/auth/
SELECT-only/Ollama gates remain open. See [test plan](test-plan.md),
[acceptance matrix](phase-four-acceptance.md) and [ADR 0007](adr/0007-durable-fake-effects.md).
