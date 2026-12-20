# Phase 5 offline failure/regression review — P5-04

Baseline: `73ad67a`, P5-01–03 with **2,883 passing tests**. P5-04 reviews the
implemented exact cache, metadata router and bounded fake dispatch/local ledger.
It adds no service, SDK, external connection or automatic production composition.

**Outcome: PASS OFFLINE for the named subsets below.** Full Phase 5/S07/FR-07/G4,
real E2E-03/AT-03, E2E-07/AT-07 and BEN-01/02 remain **NOT ACCEPTED / PENDING**.
Prior G3/provider/Ollama/BNPL/auth/read-only credential and runtime gates stay open.

## Review evidence and corrections

The new [regression file](../tests/integration/test_phase_five_regressions.py) adds
**52 cases**. Forty-two failed on the baseline before fixes. Ten compatibility/
synthetic-composition controls cover valid receipts and cross-module accounting.
Existing fixtures, prior test oracles, schema fields/versions, configured limits,
provider bindings and disabled live execution paths are unchanged.

| Reproduced gap | Correction / evidence |
| --- | --- |
| Cache policy authorize/check throws after task cancellation is requested | Cancellation wins over both typed and unknown error normalization at initial/final access boundaries; retained entries/bytes unchanged |
| Cache clock raises/returns invalid value after requesting cancellation | Final cancellation guard runs even when clock validation fails; no hit or write |
| Router authorize/check throws after requesting cancellation | SELECTED/check results cannot publish and cancellation is not replaced by FORBIDDEN/PROVIDER_UNAVAILABLE; fresh later checks remain usable |
| Budget breach followed by explicit verification block or malformed settlement | BUDGET_EXCEEDED remains the ledger's original block; remaining accepted receipts can settle, but no new reserve or successful publication is allowed |
| SETTLED receipt claims smaller charge than known/partial/unknown usage | Decode requires exact common settlement math: known usage charged, unknown capacity retained, one fake call and zero tools |
| Fake result task snapshot undercovers local attempt tokens/cost | Task charge must cover the sum of this invocation's settled charges; global task totals may exceed local totals |
| Two attempts alias one reservation ID | Distinct receipt IDs required, in addition to unique targets, contiguous attempt numbering and exact scope/ledger/input history |

Settlement calculation now has one pure definition shared by core validation and
the local ledger. Legitimate zero measurements, partial/unknown usage and known
overrun receipts still decode; an overrun is retained as evidence, not rewritten
into a within-bound value. The original budget block is monotonic in this ledger;
local errors may still report a later verification failure without erasing it.

## Implemented-scope acceptance matrix

PASS OFFLINE applies only to the environment, capability and evidence in that row.
It does not close the complete catalogue item or a production acceptance gate.

| Area / plan | Reviewed environment and evidence | Status / boundary |
| --- | --- | --- |
| P5-01 / GAT-01 exact key | Cache contract/integration suites: tenant/principal/permission revision/input/source/snapshot/date/prompt/model/config/schema pins; canonical equivalent ordering/timezones | PASS OFFLINE; caller pins actual request, no production identity/source verifier |
| P5-01 / GAT-01 access | Current synthetic user/role/scope/version/source grants before entry access and release; denied warm entry has zero storage reads | PASS OFFLINE; current source ACL integration and API principal binding pending |
| P5-01 / GAT-02 freshness | TTL boundary, version drift, revoke/regrant, scoped invalidation and in-progress generation guard | PASS OFFLINE local instance; no Redis/durable TTL or distributed invalidation proof |
| P5-01 / GAT-03/04 subset | Read-only result DTO, no dispatch/approval/idempotency receipt or fuzzy mode; exact near-match hard negatives | PASS OFFLINE typed subset; caller classification still required, semantic cache disabled |
| P5-01 / GAT-07 subset | Corrupt JSON/key/size/checksum/expiry causes safe failure and reservation cleanup; policy outage never returns stale warm data | PASS OFFLINE local faults; real Redis outage/recompute policy integration not implemented |
| P5-02 / GAT-05 authority | Exact model target/data allowlists before estimation; forbidden cheapest target never evaluated, restricted data remains local, no Admin bypass | PASS OFFLINE synthetic profiles/grants; residency/identity/data classification are app-owned assertions |
| P5-02 / GAT-05 selection | Capability, complete known estimates, quality/latency/declared budget filters; fixed Decimal cost/tie rules; bounded no-route reasons | PASS OFFLINE configuration; no measured quality/price/latency guarantee or task reservation |
| P5-03 / GAT-06 authority | Explicit default-off fake-dispatch grant plus scope; actual-message digest, binding drift and pre-call/post-call current policy checks | PASS OFFLINE FakeLLM-only; routing decisions remain dispatch-disabled for real paths |
| P5-03 / GAT-06 budget | Scoped exact local receipts, atomic expected-revision holds, concurrency, accept/settle/refund, invalid/unknown/overrun handling and fixed task deadline | PASS OFFLINE same retained ledger instance; no durable/distributed budget, recovery or global task-ID fencing |
| P5-03 / GAT-06 fallback | Only explicit transient timeout/unavailable; unique targets, max attempts, fresh route/budget/permission, hidden retries rejected | PASS OFFLINE fake calls; no real provider or exactly-once/idempotency acceptance |
| P5-03 / failure lifecycle | Before-entry refund, accepted-call accounting, in-flight revoke/cancel, no-yield/cancel-suppressing timeouts and blocked-task publication | PASS OFFLINE trusted test coroutines; no hard process preemption or live billing proof |
| P5-04 / cancellation | Thirty new cache/router error-race cases across authorize/check/clock and select/check boundaries | PASS OFFLINE; cancellation propagates, no operation is published on these paths |
| P5-04 / receipt/block integrity | Twelve new budget-block/receipt/result rejection cases plus valid zero/partial/unknown/overrun controls | PASS OFFLINE consistency; metadata is not a signed receipt or hostile-store authority |
| P5-04 / synthetic composition | Cold cache → fake generation → exact final-model cache; authorized warm hit does not dispatch, exhausted call budget untouched; source revoke/capacity write failure never refunds/retries completed fake work | PASS OFFLINE test-owned composition only; no new app/API/worker/harness integration |
| P5-04 / task versus invocation | Global task accounting can include other accepted calls while response usage covers its own invocation | PASS OFFLINE lower-bound validation, not equality or complete distributed audit |

The Phase 5 focused command exercises **346 cases**: 127 cache, 73 routing,
94 fake-dispatch/ledger and 52 review cases. The cross-module tests explicitly
compose the existing ports inside tests, reusing synthetic fixtures. They do not
introduce automatic cache writes/recompute or claim deployment wiring exists.
In particular, a fallback reply is cached only under its **actual final model**;
an allowed warm read requires no new provider reservation or call.

## Commands and proof limits

Local validation: **2,935 full-suite tests passed** (baseline 2,883 + 52),
Ruff lint/format and strict mypy **120 source files** pass. This is regression
evidence, not a measured benchmark or acceptance of the complete Phase 5 scope.
`uv build` produces wheel/sdist; the four changed source files in the wheel and
new tests/matrix/ADR/diagram in the sdist match the checkout. All three smoke
entrypoints also pass from the wheel outside the checkout: cache MISS/HIT uses
one fake call, metadata routing uses zero calls, and fake fallback uses two calls/
180 tokens/configured USD 0.0003 with zero pending reservations. These are
synthetic configured values. All reported real gates remain PENDING.

```powershell
uv run ruff check .
uv run ruff format --check .
uv run mypy aegis apps
uv run pytest -q
uv run pytest -q tests/integration/test_phase_five_regressions.py
uv run python -m apps.cache_smoke
uv run python -m apps.routing_smoke
uv run python -m apps.fake_dispatch_smoke
```

Injected callbacks model local task cancellation, policy failures and metadata
inconsistency. They are not actual crashes, power loss, remote storage outages or
proof that arbitrary hostile ports obey their contract. Cache and policy checks
remain point-in-time; there is no atomic policy-to-cache/provider transaction.
Synchronous policy/clock ports must remain trusted/bounded. Caller still owns
global cancellation, identity/source verification and task lifecycle.

## Gates that remain pending

| Gate | Status / evidence still required |
| --- | --- |
| Live providers / Ollama and actual model profiles | PENDING: real compatibility, tokenizer/output/pricing bounds, residency and measured quality/usage |
| Production identity / source ACL / data classification | PENDING: authenticated fresh identity, live resource checks, endpoint attestation and integration evidence |
| Redis / durable cache and distributed invalidation | NOT IMPLEMENTED / PENDING: adapters, outage behavior and cross-process freshness |
| Semantic cache / learned routing quality | DISABLED or PENDING: representative hard negatives, held-out validation and approved thresholds |
| Durable/distributed budget and recovery | NOT IMPLEMENTED / PENDING: shared ownership, restart/resume, interrupted settlement and durable cancel state |
| Idempotency / duplicate dispatch | PENDING: exactly-once is not claimed by local receipts, task IDs or repeated selection |
| Worker/API/harness/cache-to-dispatch integration | PENDING: production composition, reservations around all real operations and current-access publication |
| E2E-03/AT-03, E2E-07/AT-07 and full S07/FR-07/G4 | NOT ACCEPTED: synthetic component tests do not close real acceptance |
| BEN-01/02 and RQ quality/cost/latency targets | UNMEASURED / PENDING: reproducible paired live/representative runs, valid denominators and missing usage |
| BNPL/schema/auth/read-only credentials | PENDING: original live mapping/auth/SELECT-only evidence unchanged |
| Sandbox / G3 / E2E-06 / AT-06 | NOT ACCEPTED: profile and all 18 isolation scenarios unchanged, every scenario NOT_RUN |

No Docker connection or submitted code execution occurred. No benchmark savings,
coverage percentage, remote CI or security certification is inferred from local
test counts. See [ADR 0015](adr/0015-phase-five-failure-review.md) and
[scope checklist](scope-checklist.md).
