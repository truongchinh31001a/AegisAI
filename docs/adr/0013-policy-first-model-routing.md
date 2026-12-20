# ADR 0013 — Policy-first metadata-only model routing

Status: Accepted for P5-02 offline selection; dispatch and real acceptance pending.

## Context

GAT-05 requires filtering allowed models/data policy before ranking by quality,
cost and latency. Exact caching P5-01 does not select or invoke models. Live model
profiles, budget reservation and fallback execution are not yet implemented.

## Decision

Define pinned targets, bounded catalog/request/estimates, authorization, decision
and policy/router ports in core. Implement deterministic selection and synthetic
current policy in gateway, with explicit metadata-only smoke in apps. No provider
client, prompt body, credentials or endpoint URL belongs to the selector.

Filter exact target/user/role/task/data grants and current permission revision
before estimation. Cloud requires explicit permission; restricted data is always
local in policy/router/decision checks. Filter mode/capacity, known estimates,
quality/latency thresholds and declared budget. Rank by estimated cost, latency,
descending quality and stable ID. Missing estimates exclude, never imply free.
Use fixed Decimal cost arithmetic and exact tie-breaking independent of ambient
precision. All catalog/profile numbers are configured estimates, not benchmarks.

Recheck current policy/cancellation before publishing any decision. `check` also
requires the same fresh request/catalog and recomputes the optimal selection,
then rechecks policy. Tenant revisions prevent reuse after revoke/regrant. Unknown
policy failures become safe typed errors, never old-route or forbidden fallback.

Decisions keep dispatch disabled; no-route has no candidate/cost. A selection is
neither a single-use authorization nor a reservation. Existing Ollama/cache/harness
compositions remain unchanged; execution/budget/fallback work is a separate scope.

## Consequences

Offline tests can verify policy ordering, eligibility, stable choices and stale/
malformed/cancelled outcomes without real calls. Production roots must authenticate,
classify actual data, bind actual inputs, attest real target properties and supply
fresh budget state. Estimates are not measured usage or proven resource bounds.

No atomic policy-to-dispatch transaction, provider availability/quality guarantee,
distributed reservation or production data-policy acceptance follows from this
selector. GAT-06, live integration and full G4 remain pending. See
[routing design and limits](../routing.md).
