# P5-01 authorized exact read cache

P5-04 [offline review](phase-five-acceptance.md) adds failure/regression evidence.
Cancellation guards also run when policy or clock normalization throws; pending
task cancellation cannot be replaced by a policy/provider error. Synthetic tests
compose cache with fake dispatch only to check reuse, revoke and incurred-charge
boundaries; production cache/dispatch integration remains pending. Counts below
describe P5-01, not the current full suite.

P5-02 adds a separate [metadata-only model selector](routing.md). The P5-01 limits
and counts below remain historical; cache/dispatch integration is still pending.

P5-01 implements an ephemeral, bounded **exact cache for read-only result data**.
It is an offline foundation for S07/FR-07, not full Phase 5 or G4 acceptance.
There is no Redis, semantic matching, model router, producer dispatch, retry,
task-budget integration or API/worker wiring. All previous live gates stay pending.

```powershell
uv run python -m apps.cache_smoke
uv run pytest -q tests/contracts/test_cache_contracts.py tests/unit/gateway tests/integration/test_exact_cache.py
```

The smoke explicitly composes synthetic source grants, an in-memory cache and
FakeLLMProvider. Cold MISS calls the fake once; warm HIT returns its stored data.
It also reports cross-tenant MISS, Viewer denial, revoke/regrant, invalidation and
TTL-boundary decisions. This is not a measured live-model saving or benchmark.

Baseline `89d5ea8`: 2,589 tests. P5-01 adds **127 cases** (43 contracts, 18 policy
unit, 66 integration/failure). Full local suite: **2,716 tests passed**; Ruff
lint/format and strict mypy (111 source files) pass. Existing prior-phase test
oracles/fixtures and sandbox profile/isolation inventory remain unchanged.

## Contracts and module boundaries

[Core contracts](../aegis/core/cache.py) define the following internal models/ports:

| Contract | Meaning |
| --- | --- |
| `CacheDependency` | Application-resolved resource/version/checksum within the pinned snapshot |
| `ExactCacheContext` | Read-only namespace/task/input digest, snapshot/as_of and source/prompt/model/retrieval/config/schema pins |
| `CacheAuthorization` | Current principal/context/policy revision, bound to read/write/invalidate |
| `ExactCacheKey` | Versioned context plus tenant, full principal fingerprint, policy version and revision |
| `CacheValue` | `read_only_result` JSON data; no dispatch or idempotency receipt |
| `ExactCacheEntry` | Key/value with checksum, byte size and local-clock creation/expiry |
| `CacheLimits` | Bounded entry count/bytes and default/maximum TTL |
| `CachePolicy` / `ExactCache` | Injected synchronous live policy checks and async get/put/invalidate API |

[InMemoryExactCache](../aegis/gateway/exact_cache.py) and the
[synthetic policy](../aegis/gateway/cache_policy.py) live in aegis.gateway. They use
only core/validation/standard-library dependencies, without infrastructure clients.
[apps.cache_smoke](../apps/cache_smoke.py) owns composition and fake generation.
The architecture guard now includes gateway. Existing RAG document-vector caching
is unchanged and is not silently replaced by this result cache.

The application must supply a freshly authenticated Principal, classify the operation
as read-only, validate result semantics/schema, resolve current dependencies and
pin the actual request. `cache_input_digest` hashes exact canonical JSON input bytes
(131,072-byte cap), without case/whitespace/paraphrase normalization. The input must
include currency/date/filters and all materialized user data; prompt/model/config
pins cover the other result-affecting inputs. A key hash is not authentication,
encryption, an integrity signature or proof of semantic equivalence.

## Key and current access

Every key includes tenant, user/roles/scopes/policy fingerprint, policy version,
tenant permission revision, namespace, task type, input digest, snapshot, UTC
`as_of`, source identities/version/checksum, prompt hash, model provider/name/
revision, retrieval version, configuration hash and output-schema hash. Dependency
ordering, timezone-equivalent instants and role/scope set ordering are canonical.
Different users conservatively get separate keys even if their permissions match.

```mermaid
flowchart LR
    Request[App-owned context + fresh Principal] --> Auth[Current policy / source pins / ACL / effective date]
    Auth --> Check[Recheck bound authorization before entry access]
    Check --> Key[Exact tenant / principal / revision / provenance key]
    Key --> Stored[Bounded in-memory lookup]
    Stored --> Validate[TTL / exact key / strict JSON / checksum / size]
    Validate --> Fresh[Fresh policy + cancellation / invalidation / TTL checks]
    Fresh --> Hit[Detached HIT data or MISS]
    Deny[Denied / unavailable policy] --> Error[Safe typed failure; no warm-entry fallback]
```

The local policy requires both explicit user and role grants plus `cache:read`.
Population additionally requires `cache:write`. Invalidation requires
`cache:invalidate`, explicit Admin role/grant and the source scope; Admin does not
bypass read checks. Only same-tenant Admin with `cache:manage_grants` can replace
local grants. Empty grants deny. Snapshot, every dependency pin and the half-open
source interval `[effective_from, effective_until)` are checked at the requested
business read point. Changing a grant advances its tenant revision, including
revoke/regrant under an unchanged version string, so old keys cannot revive.

These grants are synthetic source authority, not a production identity verifier or
an adapter checking real RAG/MCP ACLs. Production CachePolicy must consult current
identity, source permissions/pins/effective intervals at each use. Caller-supplied
context/role fields or possession of a hash cannot replace that port.

## Storage, TTL and invalidation

Default limits: 256 entries, 131,072 encoded bytes per complete entry and 8 MiB total;
default TTL 300s, maximum 3600s. Hard configuration ceilings are 4096 entries,
2 MiB per entry, 64 MiB total and 86400s TTL. Result value bytes additionally cap at
1 MiB. Entry byte accounting includes metadata/provenance, not just the body.
Zero entry/total-byte capacity disables retention but still checks authorization.

A bounded LRU evicts least-recently-used entries for count/byte pressure. Writes
reject oversized values before eviction, prune expired entries, and replace an
exact key without leaking its committed reservation. Stored JSON strings and
freshly decoded hits detach nested mutable data from callers. Repr/public errors
omit result bodies. No raw inputs are retained in keys.

TTL uses an injected local monotonic clock, never source `as_of`. At `now >= expiry`
the result is a MISS; expiration is checked again after the final policy callback.
A write expiring before commit is skipped. Cancellation and invalidation are checked
after the last clock read as well, before touching LRU/entries or returning a result.
Four follow-up regressions reproduced stale publication/write and an unnormalized
KeyError in these clock-callback windows before the fix. Invalid/non-finite/backward clock readings
fail safely; unrepresentable TTL intervals are refused. Expiry pruning is lazy on
the addressed lookup and across entries on writes. Entry counts can include expired
retained data until such pruning. These timestamps are not portable across process
restart; there is no durable store/restart TTL claim.

`invalidate(context, principal)` clears that tenant/namespace/task-type/snapshot
across all user/version keys. It returns no existence/count information. Other
tenants/scopes remain intact. A local invalidation generation also prevents an
already-running synchronous lookup/write from publishing across a reentrant
invalidation. This guard is conservatively cache-wide for in-progress operations.

## Failure and acceptance boundaries

| Case | Decision |
| --- | --- |
| Missing permission / stale identity version / source mismatch | FORBIDDEN before entry access; no warm result or existence response |
| Same input with different authorized key pins | MISS; no fuzzy/semantic lookup |
| Revoke during lookup/write or revoke/regrant | Deny publication/write; old revision cannot be reused |
| Corrupt JSON/key/size/checksum/expiry metadata | VERIFICATION_FAILED; drop corrupt entry using its committed byte reservation; never silently recompute |
| Unknown policy exception | Safe PROVIDER_UNAVAILABLE; no warm-cache fallback or automatic provider call |
| Pending task cancellation at access/publication | Propagate CancelledError; no successful hit/write |
| Disabled/expired/evicted/missing entry | Authorized MISS; caller separately enforces recompute budget/policy |
| Artifact creation, approval, RUN_CODE or tool-dispatch caching | No such operation contract; idempotency/reconciliation belongs to the operation layer |

The API returns stored read data, not verified TaskState.SUCCEEDED, source truth,
financial correctness or an action to execute. A trusted root must not relabel a
side effect as a read. Integrity checks detect local inconsistency; a hostile party
rewriting coherent body/checksum/authority is outside this in-memory reference.
The lock serializes local cache storage only. Policy and cache are not an atomic
transaction; checks are point-in-time. Policy methods are synchronous/trusted and
must remain bounded; there is no network timeout or distributed revocation proof.
Each later consumer must authorize again at its own use/publication boundary.

GAT-01/02 and the typed read-only/semantic-off GAT-03/04 subset have offline evidence;
GAT-07 covers corrupt local entries/policy failures only. Redis outage/adapters,
embedding/retrieval cache integration, router/fallback, actual end-to-end auth,
held-out false-hit/cold-warm cost/latency benchmarks and full S07/FR-07/G4 remain
**PENDING**. G3/real-runtime acceptance remains open; all 18 isolation scenarios are **NOT_RUN**;
live Ollama/providers, BNPL/schema/auth/read-only credentials, production auth and
full harness/worker integration are unchanged/pending. No daemon or submitted code
was run. See [test plan](test-plan.md) and [ADR 0012](adr/0012-authorized-exact-cache.md).
