# ADR 0008 — Durable fake-effect publication and recovery validation

Status: Accepted for P4-08 offline review only; real runtime gates remain open.

## Context

P4-07 supplies local admission/outcome persistence and a co-located fake backend
gate. Review reproduced pending cancellation being swallowed, publication of
uncommitted terminal models and mismatched ownership/CREATE/START restore history.

## Decision

Add an internal fenced effect read port and compare the full terminal record after
completion/recovery. Keep current authority checks around publication and check
pending task cancellation/elapsed deadline after the last synchronous review.
Preserve pending cancellation when a backend substitutes an error for CancelledError.
Retain truthful fake accounting even when publication is denied. Never replay effects.

Tie an issued ownership snapshot to the current journal's historical revision,
state and fence. When a START fake receipt exists, verify its APPLIED CREATE and
resource dependency on every decode/recovery/takeover. Refuse inconsistent data
before advancing the ownership fence; do not silently repair or reset authority.

Keep the existing schemas, capacities, disabled execution and wire operations.
Core/domain retain only contracts/orchestration; concrete SQLite validation stays
in apps. No production transport, execution service or secret recovery is added.

## Consequences

Terminal publication and tested partial restores now have stronger offline checks.
The fake backend still shares SQLite's transaction domain, cancellation is
cooperative, and read-back is not an atomic remote effect transaction. Coherent
whole-store rollback, malicious storage, real crashes/power loss/restore, production
identity, independent backend fencing and runtime isolation remain separate gates.
See [review, evidence and recovery matrix](../sandbox-effects-review.md).
