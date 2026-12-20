# ADR 0016 — Independent structured-summary verification

Status: Accepted for P6-01 offline subset; full Phase 6/S08/FR-08/G5 pending.

## Context

The repository has retrieval evaluation and exact-source excerpts, but no reusable
checker for a structured numerical candidate against an independent oracle.
EVAL-01 requires deterministic failures to prevent verified publication, including
when an advisory judge would approve. Real BNPL schema/auth/runtime gates are open.

## Decision

Add core contracts and an evaluation-domain verifier for one concrete shape:
synthetic BNPL per-currency summaries. Reuse BNPL types without changing their
schema or weakening validation. Require all provenance fields explicitly at the
candidate boundary because the existing MCP DTO defaults version fields.

Resolve an independent oracle through an injected core port that never receives
the candidate. Bind full scope and principal and recheck current authority before
comparison and before report release. Keep the synthetic reference implementation
and MCP composition in apps; evaluation imports only core and its own package.

Require all nine deterministic checks. FAIL wins over UNKNOWN, which wins over
PASS. Unavailable data is incomplete; it cannot be verified or converted to zero.
Accept only structured claims, with no judge vote, extra prose or artifact claims.
Record sanitized, reproducible consistency metadata rather than publishing raw
data or a task success credential. Preserve deadline and pending cancellation even
on failing source ports. Do not retry, repair or dispatch providers here.

## Consequences

The original independent synthetic oracle is pinned and bundled for wheel use;
producer output is computed through the existing read-only synthetic MCP gateway.
No oracle label is supplied to a model. Report checksums validate internal
consistency, not authenticity. Trusted synchronous ports cannot be forcibly
preempted, and current checks are not a remote atomic publication protocol.

This implements an offline EVAL-01 subset. Dataset expansion, task runner/metrics,
bounded repair, semantic and artifact verification, live auth/oracle/data, durable
worker publication and benchmark acceptance remain pending. Prior G3/G4/live gates
and all 18 NOT_RUN isolation scenarios stay unchanged. See [scope and tests](../verification.md).
