# P4-10 independent fake backend failure/recovery review

P4-11 adds an [optional local interprocess bootstrap coordinator](sandbox-coordinator.md).
Counts and single-process limitations in this P4-10 review describe its historical
baseline and the retained legacy path; real/distributed acceptance stays open.

P4-10 reviews the [P4-09 two-store reference](sandbox-independent-backend.md).
Backend B remains the independent fence/outcome authority; journal A retains
admission/acknowledgement. No new wire operation, schema, capacity, dependency or
execution capability is added. No daemon or submitted code is run.

```powershell
uv run pytest -q tests/integration/test_sandbox_independent_recovery.py
uv run python -m apps.sandbox_independent_effects
```

Baseline `ffd05e4`: 2,503 tests. The review adds **44 cases**. Twenty-five cases
failed on that baseline; two more reproduced a fence changing during read-back
COMMIT, and four reproduced direct backend close rewriting terminal contradictions,
before their follow-up fixes. Thirteen additional cases cover compatible pending
recovery, read-only terminal recovery and failed read-back acknowledgements.
Existing P4-09 test fixtures/oracles are preserved and reused by the new file.
Full local suite: **2,547 tests passed**; Ruff lint/format and strict mypy
(106 source files) pass. These are regression results, not runtime benchmarks.

## Reviewed gaps and corrections

| Reproduced failure | Current behavior |
| --- | --- |
| Credential/policy/fence lost after lookup/register/apply/close COMMIT | Exact backend read-back and fresh authorization are required before publishing; committed facts are retained |
| Superseded quiescence reply | Verify the current committed fence before composition can claim ownership takeover |
| Superseded activation reply | Deny publication of the old ACTIVE token; caller must use explicit backend-first recovery |
| Corrupt command/event/outcome between quiesce and activate | Validate all backend evidence before enabling ACTIVE; keep SEALED on failure |
| Fence changes at read-back COMMIT | Check native backend fence again after the last read transaction, without adding another COMMIT |
| Journal already terminal but backend UNKNOWN/pending | Reject inconsistency without closing/recreating backend authority or changing pending history |
| Direct backend close receives a terminal assertion inconsistent with B | Reject before creating a tombstone or closing a pending record; caller routing cannot bypass the guard |
| Unrelated current owner supplied to acknowledge | Bind the entire immutable owner/lease/execution/tenant context before any journal write |
| Journal read routed to another effect owner | Reject before calling backend close; proof data does not substitute for caller context |
| Lookup record reuses lease ID but changes runtime/plan/token digest | Validate the complete requested lease binding, not only lease ID/effect/fence |

## Backend publication after commit

[The backend](../apps/adapters/sandbox_backend_sqlite.py) previously constructed
replies within a transaction. A returned model could therefore describe a completed
write while its caller had lost current rights or epoch during COMMIT/acknowledgement.
It now separates durable mutation from publication:

1. Commit the original metadata operation.
2. For observations/tickets, read back the exact command under the expected native
   fence. UNKNOWN requires the record still to be missing, not a stale missing-row
   result that raced registration. For bootstrap fences, validate the full store.
3. After read-back COMMIT, check the backend's native fence again through bounded
   metadata reads. Then reauthenticate the caller and, for a registered record,
   reauthorize its stored owner/lease under the requested run or cleanup scope.
4. Before returning register/apply results, recheck the caller's cancel/deadline guard.

`quiesce` and `activate` also verify their committed fence before releasing it.
Activation validates all persisted commands, events and outcomes before switching
to ACTIVE. A stale quiescence response cannot be treated as permission to advance
the ownership journal in the tested handover windows. All these backend checks
operate with the journal closed; no journal path/connection was introduced.

```mermaid
flowchart LR
    Commit[Backend metadata COMMIT] --> Readback[Exact native read-back / evidence validation]
    Readback --> Fence[Post-COMMIT native fence check]
    Fence --> Auth[Fresh service auth / stored owner and lease]
    Auth --> Reply[Publish internal synthetic fact or ticket]
    Deny[Rights / fence / storage failure] --> Keep[Retain committed fact; never replay]
```

A denied reply does not prove rollback: REGISTERED, APPLIED, ABORTED or a new control
epoch may already have committed. Outcome facts are not overwritten to manufacture
an error result. Unknown COMMIT acknowledgement, including read-back/activation
read-back, still retires that connection until pinned reopen. Bootstrap then uses
quiesce→ownership claim→activate; it never assumes a lost activation reply is usable.
Read-back failures are safe typed errors and private storage text is not returned.

## Terminal contradiction and pending recovery

[Consumer recovery](../aegis/sandbox/independent_effects.py) now looks up B before
deciding whether a close is appropriate. It also verifies that the journal record
belongs to the requested current owner and effect before any backend mutation.

| Journal / backend state | Recovery action |
| --- | --- |
| Pending / UNKNOWN | Owner-authorized backend close may create an ABORTED tombstone; UNKNOWN alone cannot acknowledge absence |
| Pending / REGISTERED or IN_FLIGHT | Close the matching owned attempt, then acknowledge the conclusive backend fact |
| Pending / APPLIED or ABORTED | Reconcile the matching fact without sending an effect; retain existing history constraints |
| ADMITTED / APPLIED | Refuse to invent missing dispatch history |
| APPLIED or ABORTED / same terminal fact | Read-only backend reconciliation and idempotent local acknowledgement |
| Terminal / UNKNOWN, pending or contradictory fact | Reject without backend close, tombstone creation or authority reconstruction |

This distinction preserves known contradictory evidence. For example, if A retains
APPLIED but a partial backend restore has lost its record, recovery leaves B UNKNOWN
instead of creating a new ABORTED record. If A retains ABORTED, missing B is likewise
not silently recreated. Normal pending obligations can still be closed using current
owner cleanup authority and the original token. No data is imported as new authority,
no history repaired, no ownership unsealed and no effect replayed.
The backend enforces terminal state/receipt consistency inside `close_effect` too;
direct port calls cannot bypass consumer routing to reconstruct contradictory facts.

[Journal acknowledgement](../apps/adapters/sandbox_independent_journal.py) now binds
the provided current owner to the original admission, including lease, execution,
tenant and immutable provenance. A valid backend proof for another owner is not
sufficient to acknowledge it under the caller's context. The consumer independently
checks the same binding, plus runtime instance/plan/token digest on lookup replies.
These are consistency checks around mandatory backend authentication, not a client
authentication mechanism or a public proof/DTO protocol.

## Evidence and limits

[The new regression file](../tests/integration/test_sandbox_independent_recovery.py)
uses one-shot callbacks after real local SQLite commits, controlled metadata
corruption/restore models and synthetic auth/policy changes. It covers all four
backend reply operations, both bootstrap replies, activation evidence, both local
terminal states, cross-owner/cross-tenant ack, misrouted reads, lease binding,
five pending backend states, read-only terminal recovery after takeover, unknown
lookup races and lost read-back acknowledgements. No test oracle was changed to
make a failure pass.

These are point-in-time local checks, not an atomic transaction across auth, A and
B, nor proof against arbitrary hostile ports/storage or coherent whole-store rollback.
The local bootstrap mutex remains single-process. Multi-process coordinator leases,
real backend authentication/fencing/outcome protocols, actual crash/power loss/fsync/
restore, runner/isolation/artifacts and full supervisor restart remain open.

The profile and all 18 NOT_RUN isolation scenarios, receipt-only wire and runtime/
runner contracts remain unchanged. No Docker connection or submitted code execution
was performed. Only the reviewed synthetic reference is accepted for continued
development; full Phase 4/FR-05/S05/G3 and E2E-06/AT-06 remain NOT ACCEPTED. Live
BNPL/schema/auth/SELECT-only credentials and live Ollama gates are unchanged.
See [test plan](test-plan.md), [Phase 4 matrix](phase-four-acceptance.md) and
[ADR 0010](adr/0010-independent-backend-recovery-review.md).
