# P5-03 bounded fake dispatch and budget reservation

P5-04 [offline review and acceptance matrix](phase-five-acceptance.md) adds failure
and compatibility coverage. BUDGET_EXCEEDED remains the ledger's block after later
verification failures; accepted receipts can still settle. Core validation and
ledger settlement now share exact known/unknown charge math. Decoded results must
have unique receipt IDs and global charged totals covering local attempts. Valid
partial/unknown and overrun evidence remains supported. Fields/versions/limits
are unchanged; historical counts below describe P5-03.

P5-03 connects the [metadata router](routing.md) to a **single-attempt synthetic
provider port** and a local task reservation ledger. Only fake generation is
enabled. There is no live provider client, Docker, submitted code, API/worker/
harness/cache integration or durable/distributed budget implementation.

```powershell
uv run python -m apps.fake_dispatch_smoke
uv run pytest -q tests/contracts/test_dispatch_contracts.py tests/unit/gateway/test_dispatch_budget.py tests/integration/test_fake_dispatch.py
```

The smoke reserves for a local fake primary, accounts its transient failure,
reselects and reserves for a different allowed local fake target, then returns its
synthetic response. The cloud-labelled fake receives zero calls for restricted
data. Reports contain configured synthetic measurements, not live savings or prices.

## Components and authority

| Component | Responsibility |
| --- | --- |
| [core dispatch contracts](../aegis/core/dispatch.py) | Task scope/caps/charge, exact reservation states, single-attempt fake binding, bounded history/result and explicit fake-dispatch policy port |
| [LocalDispatchBudgetLedger](../aegis/gateway/dispatch_budget.py) | Atomic local capacity holds, settlement/refund, scoped receipts, task lifetime deadline and blocked state |
| [BoundedFakeDispatcher](../aegis/gateway/fake_dispatch.py) | Current routing/dispatch checks, actual input pin, reserve-before-call, bounded fake calls/fallback, validation/accounting/publication |
| [InMemoryRoutingPolicy](../aegis/gateway/routing_policy.py) | Existing routing grants plus explicit fake dispatch scope/flag and current revision checks |
| [FakeDispatchProvider](../apps/adapters/fake_dispatch_provider.py) | Concrete single-attempt wrapper around FakeLLMProvider only; no SDK/retry/network factory |
| [apps.fake_dispatch_smoke](../apps/fake_dispatch_smoke.py) | Explicit synthetic composition; prior Ollama/metadata/cache smoke paths stay unchanged |

Gateway uses only core/validation/stdlib. It does not import the concrete fake or
live LLM implementation. The app-owned registry pins exact catalog targets and
`SyntheticProviderBinding(mode="synthetic-only", attempts="single")`; provider ID
must be `fake`. Raw FakeLLMProvider/live adapters/retry decorators without this
binding are rejected. A trusted application port must honor its declaration;
literal tags are not an OS execution boundary or proof against a malicious port.

`routing:select` alone is insufficient. Each call additionally requires
`routing:dispatch` and the current grant's **allow_fake_dispatch=true**, default
false. Existing exact target/user/role/task/data rules remain mandatory; restricted
data stays local. A grant replacement changes tenant revision even if only this
flag changes. Checks occur before reservation, again after reservation immediately
before provider entry, and after completion/before publication. Revoked or changed
authorization stops fallback and withholds output while retaining incurred usage.
`RoutingDecision.dispatch` remains disabled; P5-03 uses a separate `fake-only`
execution result and never enables an existing real runtime path.

## Bounds, reservation and accounting

Routing rates/quality/latency are **estimates**. Each fake binding separately
declares a trusted per-call token/cost **upper bound**. That bound must cover the
request's input-token bound plus output maximum and fit available capacity; an
estimate is never substituted for a reservation bound. This is a synthetic trust
assumption, not evidence about real tokenizer/billing behavior.

Ledger scope binds task ID, tenant, full principal fingerprint/policy version,
task type and data class. Reusing it for another scope is rejected. Caps are fixed
at construction: at most 64 calls, 1e9 tokens, configured USD cap up to 2e6 and
task duration up to 180s. The ledger retains at most 128 exact receipt histories,
including released attempts. It is in-memory, not persisted or reconstructed.
All cooperating participants of one task must share the same retained ledger
instance. Another instance is a separate budget; task IDs do not discover/fence
duplicate ledgers. Global task ownership/idempotency remains an integration gate.

Selection uses the smaller of live ledger capacity and the invocation's declared
remaining budget, subtracting this invocation's previous settled charges. An
ephemeral candidate catalog excludes already-tried targets and bindings whose
trusted bounds cannot fit. The existing router still authorizes that catalog
before estimating/ranking. Re-selection sees current grants and remaining funds.

```mermaid
flowchart LR
    Input[Scope / actual messages digest / current budget] --> Route[Current policy and eligible route]
    Route --> Reserve[Atomic reserve at expected ledger revision]
    Reserve --> Auth[Recheck dispatch permission / binding / time / cancellation]
    Auth --> Accept[Mark accepted; enter one fake provider call]
    Accept --> Settle[Settle measurements or retain unknown bound]
    Settle --> Fresh[Recheck policy / response / task-attempt deadline]
    Fresh --> Result[Fake-only response with bounded history]
    Settle --> Transient[Only explicit transient timeout or unavailable]
    Transient --> Route
```

| State | Accounting / allowed next step |
| --- | --- |
| RESERVED | Hold full calls/tokens/USD; exact receipt may RELEASE or become DISPATCHED |
| DISPATCHED | Accepted fake-port attempt; capacity cannot be refunded; must SETTLE |
| RELEASED | Never-dispatched reservation refunded; receipt is terminal |
| SETTLED | One accepted call recorded, known unused token/cost capacity refunded; receipt terminal |

The lock and expected-revision compare prevent two cooperating calls reserving
the same stale budget. A stale revision fails conservatively; no automatic CAS
retry is hidden inside dispatch. Other calls cannot spend a pending reservation.
Local storage methods hold no lock over the provider await. A snapshot may include
another call's pending capacity, explicitly reported as pending.

Known call count comes from accepted single-attempt fake-port entry. It is not a
claim that a cancelled/failed fake produced tokens or that any live request was
sent. Missing token/cost measurements remain **unknown**, and their reserved bound
remains charged. Known splits can determine charged tokens without inventing a
reported total. Local response usage aggregates all attempts of that invocation;
ledger usage/charges cover the whole scoped task across invocations and callers.

Invalid, nonfinite, unsupported or hidden-multi-call measurement metadata becomes
unknown, retains the reservation and blocks further ledger use. Supported fake
measurements are bounded to single-call counts, 1e6 input/output tokens, 2e6 total
tokens and bounded Decimal USD precision. A known usage overrun is retained as
incurred charge, blocks the ledger and stops fallback. A different in-flight
call's bound violation also blocks publication of an otherwise valid result.
No successful result can claim an unblocked within-cap accounting snapshot after
such a violation. Fixed Decimal arithmetic avoids ambient-context budget rounding.

## Fallback, deadlines and failure behavior

Default max attempts is 2, hard ceiling 4. Each exact target is tried at most once
within one invocation. Only explicitly retryable TIMEOUT/PROVIDER_UNAVAILABLE may
fall back; FORBIDDEN, invalid output, verification, internal and budget failures
do not. No retrying provider decorator is accepted and traces suggesting hidden
attempts are rejected. Every new target needs a new route, current permission
check and its own reservation. Exhausted funds never trigger an unreserved call.

The task deadline starts with the ledger and is shared across invocations.
Per-attempt timeout is capped by that remaining duration. Both asyncio timeout
expiry and post-completion monotonic time are checked, including no-yield and
cancel-suppressing fake completions. A timed-out port must cooperate or eventually
return; these are publication/deadline checks, not hard process preemption.

Cancellation propagates and prevents fallback. Before acceptance it releases the
reservation; after acceptance it settles known measurements or keeps the full
unknown bound. Pending cancellation takes priority over safe error normalization.
Caller owns global task cancellation/terminal state; there is no durable cancel
tombstone or automatic cross-worker resume in this reference.

Actual messages, their roles, output mode and output maximum must match the routing
input digest. Target binding is rechecked at use, response provider/model/mode,
usage bounds, hidden attempt metadata and output size are validated. Late, malformed
or revoked output is withheld after accounting. Policy/provider details never enter
the safe error message; failure errors retain local aggregate usage/attempts.
Returned structured actions are proposals only: no tool, artifact or code executor
exists on this path. There is no automatic cache hit/write integration.

## Evidence and pending gates

Baseline `d981699`: 2,789 tests. **94 new cases; 2,883 full-suite tests passed**;
Ruff lint/format and strict mypy (120 source files) pass locally. New tests cover bounded fake contracts, atomic
reserve/settle/refund and competing reservations, grant/scope/actual-input binding,
each fallback condition, conservative missing usage, overrun/invalid measurements,
pre-dispatch and in-flight revoke/cancel, deadlines, provider pin drift, hidden
retries, shared-task blocked publication and metadata-only action responses.
Prior-phase test oracles/fixtures remain unchanged.

Only the local **fake GAT-06 subset** is implemented. Real provider dispatch,
source/identity/data-class validation, endpoint/tokenizer/price bounds, durable/
distributed reservation and recovery, exactly-once/idempotency, worker/task/API/
cache integration and live measured G4/E2E-07/AT-07 acceptance remain **PENDING**.
Previous Ollama/BNPL/schema/auth/read-only credential gates stay open; full S07/
FR-07/Phase 5/G4 is not accepted. G3 remains open and all 18 isolation scenarios
remain NOT_RUN. No Docker or submitted code was executed. See
[test plan](test-plan.md) and [ADR 0014](adr/0014-bounded-fake-dispatch.md).
