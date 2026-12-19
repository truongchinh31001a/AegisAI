# ADR 0009 — Independent fake backend fence and outcome authority

Status: Accepted for P4-09 local synthetic reference only; real runtime gates open.

## Context

P4-07/08 backend effects share the ownership SQLite authority. They cannot establish
an independent outcome when that file is unavailable or distinguish an acknowledgement
cache from a backend fact. P4-09 authorizes only a fake backend, not real execution.

## Decision

Use separate pinned files. Backend B owns epochs, attempts, outcomes and lifetime
tenant/execution/effect tombstones; journal A owns admission and cached acknowledgement.
Backend operations/authenticated lookup never read A. Unknown/missing backend state
is not absence. ABORTED requires a durable backend close/tombstone; APPLIED requires
its immutable synthetic receipt. No automatic retry or replay.

Quiesce B first, then claim A, then activate the exact new backend fence with the
current journal session. Serialize bootstrap within the local composition process.
Refuse stale activation/lower journal fences, keep old backend facts and quarantine
ownership. Multi-process coordinator serialization is a separate prerequisite;
there is no cross-file atomic commit or automatic journal-change notification.

Persist backend IN_FLIGHT before its scheduling point. Recheck own epoch, accepted
attempt, fresh service/owner/policy/token and budget/cancel guard at mutation.
Require same-epoch CREATE/resource provenance for START; do not adopt old resources.
Reconcile through independent lookup/close plus exact journal read-back and final
backend lookup. Preserve inconsistencies and deny publication instead of repairing
history or inventing missing authority.

Keep ports/contracts and authority/orchestration in aegis; concrete stores and
composition in apps. Use explicit new versions, no automatic legacy migration,
no live transport, execution enable flag or new wire endpoint. Bootstrap/admission
assertions are trusted application ports, not production workload authentication.

## Consequences

Ordinary file reopen, independent lookup, backend fencing and two-store failure
windows are testable offline. Two SQLite files on one host do not prove deployed
backend fencing, distributed exactly-once, coherent rollback resistance, power-loss
durability or real orphan/cleanup/isolation. Those acceptance gates remain open.
See [semantics, bounds, recovery matrix and evidence](../sandbox-independent-backend.md).
