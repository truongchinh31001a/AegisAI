# ADR 0017 — Bounded repair with independent re-verification

Status: Accepted for P6-02 offline EVAL-02 subset; full G5 pending.

## Context

P6-01 can reject incorrect structured summaries but has no bounded repair path.
EVAL-02 requires a repaired candidate to pass deterministic verification before
publication and requires failure/incomplete outcomes when repair cannot finish.
The repository already has scoped fake dispatch and reservation accounting.

## Decision

Introduce core repair contracts and an evaluation-domain loop over injected
verifier and one-call fake repair ports. Keep the oracle fixed across attempts,
reverify before exposing candidate text and before every terminal release. Do not
repair source/query/provenance/evidence failures; missing data stays incomplete.
Stop on repeated failed output or configured call/deadline limits. Return raw
candidate text only when the final fresh report passes all mandatory checks.

Apps composes the existing fake dispatcher, single local fake provider and retained
local ledger. A composed policy checks current oracle authority plus explicit
repair and dispatch permission at actual dispatch boundaries. One repair means one
gateway attempt; no transient retry/fallback and no alternative budget engine.
Send only untrusted candidate text and failure check names to the fake provider;
never send the independent oracle or expected values.

## Consequences

Known/unknown and failed/cancelled call accounting reuse the existing ledger.
Exceptions withhold results while the caller retains incurred task accounting.
This is an explicit synthetic composition, separate from live demo, conversations,
Ollama defaults and worker/API task publication. Scripted correction does not
demonstrate actual model reasoning or a measured benchmark improvement.

Reports/receipts prove local consistency, not authenticity or durable recovery.
Source checks remain point-in-time; trusted blocking ports are not preempted.
Full task-state integration, production auth/model/oracle, durable/distributed
budget/recovery, held-out datasets and semantic/artifact verification remain open.
Existing local live/Compose acceptance remains separate and unchanged. See
[scope, evidence and pending gates](../summary-repair.md).
