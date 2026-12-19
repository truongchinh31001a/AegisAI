# ADR 0012 — Authorized exact read cache with explicit provenance

Status: Accepted for P5-01 offline foundation; full Phase 5/G4 and real gates pending.

## Context

S07/FR-07 requires authorization before reuse, exact scope/version keys, TTL,
invalidation and no side-effect replay. P2-03 has a document-vector LRU but no
general result-cache contract. P5-01 authorizes exact caching only; Redis, semantic
matching, routing and live integration are outside this task.

## Decision

Define versioned context/key/value/entry, policy authorization, bounds and ports
in core. Implement bounded ephemeral exact caching and synthetic current policy in
gateway, with explicit fake composition in apps. Preserve the existing RAG cache.
Extend the dependency guard to gateway; no FastAPI/apps/infrastructure enters aegis.

Key by tenant and full principal fingerprint plus current permission revision,
input digest, snapshot/as_of and source/prompt/model/retrieval/config/schema pins.
Restrict reuse to the same user conservatively. Normalize only equivalent UTC
instants, set/order metadata and canonical JSON; never infer paraphrase equivalence.

Authorize before entry access and recheck before returning a detached hit or
committing a write. Source version/ACL/date and current identity checks are mandatory
policy responsibilities. A version string alone cannot distinguish revoke/regrant;
tenant revisions prevent revival of old entries. A separate local generation fences
in-progress publication across explicit invalidation. No implicit Admin read bypass.

Store immutable JSON strings with exact provenance, TTL and checksum/byte checks.
Use local monotonic TTL and bounded LRU count/bytes. Scope invalidation by tenant/
namespace/task/snapshot across all principal keys. Never call/retry a producer from
the cache: an authorized MISS delegates recompute policy/budget to composition.
Corruption/policy failure is a typed failure, not an excuse to return warm data.
Expose only `read_only_result`; dispatch, approval and idempotency are separate.

## Consequences

Tests can establish local exact matching, current authorization, revoke/regrant,
TTL, scope invalidation, bounded storage, corruption and cancellation decisions.
They cannot establish production authentication, live source ACL integration,
distributed revocation, durable TTL, output semantic correctness or cost savings.
Caller must pin all actual result-affecting inputs and authenticate/classify/verify
results; internal hashes and literal read-only tags do not prove those decisions.

The cache lock is not atomic with external policy. Network/Redis adapters, router,
fallback, task-wide budget, held-out evaluation and live provider/BNPL/runtime gates
remain pending. See [semantics and limits](../cache.md).
