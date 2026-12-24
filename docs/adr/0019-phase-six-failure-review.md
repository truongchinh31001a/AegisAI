# ADR 0019 — Phase 6 release, history and accounting failure review

Status: Accepted for P6-04 offline subsets only; full Phase 6/G5 pending.

## Context

P6-01–03 add structured summary verification, bounded fake repair and versioned
conformance evaluation. Review reproduced late/cancelled publication during final
validation, inconsistent repair histories/receipt metadata and valid incurred
usage discarded when an observation envelope fails validation.

## Decision

Recheck deadline/cancellation after final repair result decoding and final external
evaluation report reading. A successful validator does not exempt its work from
the shared invocation/run deadline. Preserve pending cancellation even if a final
reader throws before producing a value.

Share the existing repairability rule between core requests, loop and result
reader. Intermediate history cannot continue after unsafe source/evidence or a
repeated failed candidate. Admit each fake reply before advancing: one local fake
call, stable ledger/scope/budget, advancing revision, distinct receipts and task
charges covering all accepted local repair receipts. Other task work may settle
unused capacity; do not impose global token/USD monotonicity.

Validate usage independently when an evaluation envelope is malformed. Preserve
valid known/partial/zero measurements while still failing the row; invalid/missing
measurements stay unknown. Keep fields, versions, configured limits, fixtures/
oracles, module boundaries and real execution paths unchanged.

## Consequences

Twenty-one baseline failures were observed before fixes. The 34-case review also
covers admission, final-reader error and usage/accounting compatibility controls.
Corrections change three production modules and add no service, SDK or live wiring.
The offline acceptance matrix names implemented subsets and leaves real gates open.

Hashes/history validate local consistency, not authenticity or durable recovery.
Point-in-time policy checks and cooperative deadlines do not prove atomic remote
publication or hard preemption. Full task/repair evaluation, representative held-out
data, real auth/oracle/model/BNPL, durable worker/budget and quality/benchmark/G5
acceptance remain pending. Prior local live/Compose evidence stays separate and
all eighteen sandbox isolation scenarios remain NOT_RUN. See the
[Phase 6 offline matrix](../phase-six-acceptance.md).
