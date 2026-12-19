# ADR 0007 — Durable synthetic effect admission and backend fencing

Status: Accepted for P4-07 offline local reference only; real runtime acceptance open.

## Context

P4-06 reviews intents without consuming them. A saved review cannot prevent two
consumers dispatching or an old backend action crossing a takeover. Lost replies
also separate a backend fact from a consumer's recorded outcome. P4-07 authorizes
only fake effects, with crash/revoke/cancel tests and no real execution.

## Decision

Persist a single admission per lease/CREATE-or-START and a durable DISPATCHING
marker. Keep immutable issued ownership/session pins, consumer identity, bounded
revision history and terminal APPLIED/ABORTED states. UNKNOWN preserves ambiguity.
Separate the fake backend receipt commit from consumer acknowledgement so lost
reply/ack windows can be exercised. Never resend an effect automatically.

Use an explicit new-file SQLite extension of the ownership journal, with pinned
reopen and no silent legacy migration. Enforce current fence/ownership/admission
and fresh authority inside the fake mutation transaction. START needs its exact
synthetic CREATE resource. New trusted takeover validates extension evidence in
the same transaction as ownership fencing/quarantine.

Recovery requires current owner cleanup authority and original lease/token. Read
the persisted synthetic receipt: record APPLIED if present, otherwise atomically
close admission as ABORTED so late fake apply is denied. Keep the ownership seal;
recording an effect fact cannot authorize new execution, adoption or cleanup.

Keep core ports/domain orchestration separate from apps SQLite/fake implementation.
Execution stays disabled, backend mode synthetic-only, and no wire effect endpoint
or real transport is added. Internal callbacks are application-owned authorization
ports, not client-selected approvals.

## Consequences

Ordinary local reopen, concurrent admission, fence and lost-ack behavior are
testable without executing code. Fake effects share SQLite's transaction domain;
this does not prove distributed/real backend fencing or exactly-once effects.
Actual process/power-loss, storage restore, production auth, remote outcome lookup,
runner/isolation and end-to-end restart remain separate gates.
See [semantics, recovery matrix and evidence](../sandbox-effects.md).
