# ADR 0015 — Phase 5 cancellation and accounting failure review

Status: Accepted for P5-04 offline review only; real/full G4 acceptance pending.

## Context

P5-01–03 implement local exact caching, metadata selection and bounded synthetic
dispatch. Review reproduced error normalization masking pending cancellation,
later verification failures overwriting a budget block, and internal receipts/
results accepting undercharged or aliased accounting metadata.

## Decision

Check pending task cancellation in finally blocks around cache/router policy and
cache clock boundaries, including when they raise. Do not publish an operation or
turn a requested cancellation into a typed policy/clock error.

Keep BUDGET_EXCEEDED monotonic once a ledger records it; later local verification
failures and accepted-call settlement preserve the original block and incurred
accounting. Do not clear, refund accepted work or automatically resume the task.

Centralize exact settlement math in core and use it in ledger writes and receipt
validation. Known measurements determine charge; unknown values retain the bound.
Require zero tools/one fake call, unique reservation IDs and a task snapshot that
covers local token/USD charges while allowing other task activity.

Keep fields, versions, limits, module boundaries and bindings unchanged. Add
regressions and explicit synthetic cross-module composition only in tests; do not
wire a product service or add a storage/execution capability during review.

## Consequences

Forty-two reproduced rejection/failure cases and ten compatible/pipeline controls
verify these local boundaries. Pure schema consistency does not authenticate
receipts, attest live source data or prove distributed recovery. Cancellation and
invalidation remain point-in-time local decisions, not an atomic remote revocation
protocol. Actual auth/provider/cache/runtime/worker integration and measured G4
acceptance remain pending. See [offline matrix and gates](../phase-five-acceptance.md).
