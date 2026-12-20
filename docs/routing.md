# P5-02 policy-first model routing

P5-04 [offline review](phase-five-acceptance.md) checks cancellation even when
authorize/fresh checks throw typed or unknown errors. Pending cancellation blocks
selection/check publication; synchronous check outside an event loop still works.
The counts below describe P5-02; real acceptance gates stay pending.

P5-03 adds [separate bounded fake dispatch and local reservations](fake-dispatch.md).
Counts and no-dispatch limits below describe the P5-02 metadata path. Its decisions
remain dispatch-disabled; live execution/reservation/fallback gates stay pending.

P5-02 adds typed routing contracts and a deterministic **metadata-only selector**.
It follows GAT-05: filter allowed targets/data policy before evaluating quality,
latency and cost. It does not create providers, send prompts, reserve budget,
execute fallback or wire cache/API/worker/harness. GAT-06 and all real acceptance
gates stay pending. The existing Ollama default composition is unchanged.

```powershell
uv run python -m apps.routing_smoke
uv run pytest -q tests/contracts/test_routing_contracts.py tests/integration/test_model_routing.py
```

The smoke uses synthetic catalog/grants/estimates only. Restricted data selects a
local target despite a cheaper cloud candidate; an explicitly allowed public-data
request can select the cloud metadata target. There are **zero provider calls**.
It reports insufficient budget, revocation, stale revoke/regrant denial and
`dispatch="disabled"`. No rate/score/latency here is a live measurement.

## Contracts and boundaries

[Core](../aegis/core/routing.py) defines these internal contracts:

| Contract | Meaning |
| --- | --- |
| `RoutingTarget` | Exact target ID/provider/model/revision/residency/capability/capacity pin |
| `RoutingCandidate` | Target plus optional configured quality, latency and input/output rates |
| `RoutingCatalog` | Canonical application-owned catalog, at most 64 unique targets |
| `RoutingRequest` | Task/input digest/data class/mode/token bound and current declared budget/quality/latency requirements |
| `RoutingAuthorization` | Tenant/principal/request/catalog/policy revision and current allowed target IDs |
| `RoutingDecision` | SELECTED with exact candidate/cost or NO_ROUTE with a bounded reason; dispatch disabled |
| `RoutingGrant` | Bounded synthetic user/role/task/data-class/target permissions, cloud off by default |
| `RoutingPolicy`, `ModelRouter` | Current policy and select/check ports; no execution API |

[PolicyFirstModelRouter](../aegis/gateway/router.py) and
[InMemoryRoutingPolicy](../aegis/gateway/routing_policy.py) live in gateway and import
only core/validation/stdlib. [apps.routing_smoke](../apps/routing_smoke.py) owns the
explicit composition. Routing and exact caching remain separate; there is no
automatic use of route decisions as cache keys or dispatch credentials.

## Policy, eligibility and deterministic ranking

1. Validate app-owned catalog/request and fresh authenticated Principal. Require
   explicit same-tenant user **and** role/task/data-class grant, current policy
   version and `routing:select`. Admin has no implicit routing bypass.
2. Authorize and bind tenant/principal/request/catalog/policy revision. Recheck the
   token before scoring. Intersect exact pinned targets with the configured catalog;
   same ID with changed provider/model/revision/residency/capability is not permission.
3. Remove cloud targets unless explicitly enabled by the grant. Restricted data
   remains local even with cloud enabled; router and decision contracts independently
   enforce this rule. Forbidden candidates never enter cost estimation/ranking.
4. Require at least one declared remaining call and enough declared tokens for
   `input_token_bound + max_output_tokens`. Filter output mode and total/output
   capacity, then complete known estimates, minimum quality, maximum latency and
   estimated cost within the declared remaining USD budget.
5. Select by `(estimated cost, estimated latency, descending quality, target ID)`.
   Recheck current policy and pending cancellation before publishing any outcome,
   including NO_ROUTE. No result is cached as authorization.

```mermaid
flowchart LR
    Input[Trusted request / catalog / fresh Principal] --> Allow[Current exact target and data policy]
    Allow --> Allowed[Allowed targets only; restricted data local]
    Allowed --> Capacity[Declared budget / mode / context-output capacity]
    Capacity --> Estimate[Known configured estimates / quality-latency thresholds]
    Estimate --> Rank[Cost / latency / descending quality / ID]
    Rank --> Fresh[Fresh policy / cancellation]
    Fresh --> Decision[SELECTED or NO_ROUTE; dispatch disabled]
    Decision -. future composition .-> Dispatch[Budget reservation / provider dispatch / fallback PENDING]
```

Unknown rates/quality/latency stay unknown and exclude that candidate; missing
pricing is never assumed zero/free. Explicit configured zero rates are allowed
but are not proof that a provider is free. Estimated USD cost is
`(input bound × input rate + max output × output rate) / 1,000,000` using bounded
Decimal values and a fixed arithmetic context. Tie-breaking is independent of
catalog order and ambient Decimal precision. Token bounds come from trusted
composition, not character counting in this router.

## Outcomes, freshness and limits

| Outcome / error | Meaning |
| --- | --- |
| SELECTED / LOWEST_ESTIMATED_COST | Meets current declared filters; metadata suggestion only |
| NO_ALLOWED_TARGET | No exact allowed target remains after residency filtering |
| BUDGET_UNAVAILABLE | Declared calls/tokens or estimated USD budget cannot accommodate a route |
| CAPABILITY_UNAVAILABLE | No allowed target supports the requested mode/window/output |
| ESTIMATE_UNAVAILABLE | No capable target has all required known estimates |
| QUALITY_THRESHOLD / LATENCY_THRESHOLD | Known estimates cannot meet the configured thresholds |
| FORBIDDEN | Identity/task/data-class permission denied or authorization revoked/stale |
| VERIFICATION_FAILED | Misrouted auth, changed request/catalog or nonoptimal/foreign selection on check |
| PROVIDER_UNAVAILABLE | Safe normalization of an unknown policy failure; no old-selection fallback |

The first failed eligibility stage determines the no-route reason. A no-route
decision carries no candidate/cost and cannot pass `router.check`.

Same-tenant Admin with `routing:manage_grants` may replace local grants. At most
256 grant keys are retained. Every replacement advances the tenant revision,
including revoke/regrant with the same version string. Earlier decisions become
stale. Other-tenant grant changes do not change this tenant's revision.

`router.check(decision, fresh_request, principal)` revalidates contracts, exact
request/catalog/policy binding and the current optimal choice. Budget/input/class
changes require reselection; old metadata is never silently rebound. Check also
rechecks policy after ranking. This is not a dispatch capability, single-use token
or reservation. Repeated selection does not consume budget or prevent duplicate
dispatch; the future execution layer must reserve, meter, reconcile and authorize
actual calls. Estimates are not proven upper bounds on measured usage/cost.

The application must classify the **actual data**, bind the actual input digest,
obtain fresh budget/principal state and attest real endpoint residency/capabilities.
A model/LLM cannot label its own payload public to gain cloud access. These contracts
contain no prompt bodies, credentials or endpoint URLs. Synthetic policy is not
production authentication, source ACL verification, DLP or endpoint attestation.
Policy ports are synchronous/trusted/bounded; checks are point-in-time, not atomic
with another process or a later provider call. There is no network-health probe,
task deadline, actual latency guarantee or learned quality evaluator.

## Evidence and remaining gates

Baseline `0624389`: 2,716 tests. Full local suite: **2,789 tests passed**;
Ruff lint/format and strict mypy (115 source files) pass. P5-02 adds **73 cases** across
[contracts](../tests/contracts/test_routing_contracts.py) and
[policy/selector integration](../tests/integration/test_model_routing.py), covering
forbidden cheapest targets, restricted/public residency, capability/unknown and
insufficient estimates, budget boundaries, stable ties/Decimal precision, no-route,
misbound authorization, manager scope/capacity, revoke/regrant and actual pending
task cancellation. Existing test oracles/fixtures are unchanged.

Only GAT-05's offline selection subset is implemented. Production auth/data policy,
actual input/token/residency validation, budget reservation/settlement, dispatch/
fallback/escalation, cache/task integration, live model profiles and measured
quality/cost/latency benchmarks remain **PENDING**. Full Phase 5/S07/FR-07/G4 and
E2E-07/AT-07 are pending. Prior provider/Ollama/BNPL/schema/auth/read-only credential
gates remain open; G3 is not accepted and all 18 sandbox isolation scenarios remain
NOT_RUN. No Docker or submitted code was run. See [test plan](test-plan.md) and
[ADR 0013](adr/0013-policy-first-model-routing.md).
