# P6-02 bounded fake summary repair

P6-04 [offline review](phase-six-acceptance.md) tightens release and history
validation: deadline/cancel guards after final decode, no continued history after
unsafe evidence/repeated failed output, and per-reply admission before another
call. Retained ledger/scope/budget, advancing revision and cumulative local charges
are required; other accepted task work may still settle unused capacity. Existing
fields/versions/limits and historical P6-02 evidence below remain unchanged.

This local Phase 6 task implements an **offline EVAL-02 subset** over the
[P6-01 structured-summary verifier](verification.md). It adds a bounded
verify → repair → reverify loop and an explicit fake-only app composition. It
does not enable repair in `/ask`, conversations, worker/API, or real model paths.

```powershell
uv run python -m apps.summary_repair_smoke
uv run pytest -q tests/contracts/test_repair_contracts.py tests/unit/evaluation/test_repair.py tests/integration/test_summary_repair.py
```

The smoke starts with a synthetic summary claiming USD 600.01 instead of the
independent oracle's USD 600.00. The fake script supplies a fixed corrected
candidate; the verifier freshly checks every claim before it can be returned.
This tests orchestration, not a model's ability to discover a correction. The
oracle remains unchanged and is never serialized into repair model messages.

## Components and authority

| Component | Responsibility |
| --- | --- |
| [core repair contracts](../aegis/core/repair.py) | Bounded config, failed-candidate request, verifier/one-call fake repair ports and validated result history |
| [BoundedSummaryRepair](../aegis/evaluation/repair.py) | Shared deadline, verify-before-dispatch, stable reference, stopping rules and fresh final verification |
| [FakeSummaryRepairAdapter](../apps/adapters/summary_repair.py) | Explicit local fake target, current oracle/repair/routing authority, one existing gateway dispatch per repair |
| [smoke composition](../apps/summary_repair_smoke.py) | Existing FakeDispatchProvider + LocalDispatchBudgetLedger, original synthetic oracle and scripted responses |

Evaluation depends only on core contracts and its own package. Apps owns gateway,
policy, provider and budget composition. There is no second budget implementation
and no new SDK, service, dependency, database or transport.

`verification:repair` is explicit, in addition to current `verification:read` and
the dispatcher's `routing:select`, `routing:dispatch` and default-off dispatch
grant. The fake authority matches the configured identity/task/source/query;
Admin is not an override. The adapter pins one local fake target and one retained
ledger, configured before invocation. It uses no route fallback and sets gateway
`max_attempts=1`. A provider error ends the invocation even if marked transient.

Before each call the loop re-verifies the exact failed text. The adapter checks it
again, and its composed dispatch policy checks current source authority together
with routing/dispatch permission both before and after reservation and completion.
Scope, principal, oracle hash and reference revision stay fixed across the loop.
Drift or revoke causes a typed failure; it never silently adopts new gold.

The model receives a fixed developer instruction and a user JSON object with only
`candidate` (untrusted text) and the names of non-PASS checks. It receives no
independent expected values, oracle payload, reference hash or task/source envelope.
Values already present in the candidate remain present; this is not a content
redaction or malicious-port isolation system. Production data classification and
identity/source validation remain composition-root responsibilities.

## Stopping and publication

| Condition after fresh verification | Result / next action |
| --- | --- |
| All nine checks PASS | `VERIFIED`, reason `INITIAL_PASS` or `REPAIRED`; return only this exact passed text |
| Report INCOMPLETE | `INCOMPLETE` / `MISSING_DATA`; no repair call, no candidate returned |
| Schema valid but scope/provenance/evidence fails | `FAILED` / `UNTRUSTED_EVIDENCE`; no attempt to invent or repair source authority |
| Failed output repeats an earlier candidate hash | `FAILED` / `REPEATED_OUTPUT`; stop before another call |
| Repair limit reached | `FAILED` / `REPAIR_LIMIT`; retain reports and incurred charges, omit candidate |
| Remaining schema/numeric failure and capacity available | One permitted fake repair, followed by deterministic verification |

Every terminal path verifies the last candidate once more immediately before
return. A report supplied by a model or saved from an earlier run is insufficient.
`VERIFIED` applies only to this structured summary and is not
`TaskState.SUCCEEDED`, a permission credential or an authenticated saved report.
Consumers must reverify before later reuse or publication.

Results contain sanitized report/receipt history and task accounting. Failed raw
outputs, prompts, oracle values and exception text are omitted; only a verified
candidate is returned. The result reader enforces history length, identical scope/
identity/reference, terminal reason, distinct settled one-call receipts, retained
ledger identity, charged totals and exact final candidate hash. These are internal
consistency checks, not authenticity or durable exactly-once guarantees.

## Bounds, usage and failures

Defaults: at most **two repairs**, 32,768 candidate characters and a **20-second
shared invocation deadline**. Configuration allows 0–4 repairs, at most 131,072
characters and at most 180 seconds. The initial verification and every subsequent
verification/dispatch share the outer deadline; the verifier and gateway also
retain their own limits. Zero repairs still permits verification of the input.

The demo separately configures a retained task budget of four calls, 16,384 tokens,
USD 0.012 and the existing ledger lifetime. Each call reserves a trusted synthetic
4,096-token / USD 0.003 bound before provider entry. The configured model rates
are synthetic ranking estimates, separate from reservation bounds. Known usage
settles normally; unknown tokens/cost retain their bound. Accepted failures, late
replies, cancellation and later verification/revoke failures never refund a call.
Only unaccepted reservations release capacity. Re-running the same loop with the
same adapter shares the same remaining task budget.

Errors do not trigger repair/retry/fallback. The retained apps ledger remains the
accounting authority on exceptions and cancellation; no result or durable recovery
record is fabricated. An exception's optional usage metadata is not an aggregate
repair-run accounting report. Callers must keep the ledger and must not create a
new one to resume an exhausted task.

Cancellation propagates into active awaits; finally guards prevent source/repair
errors from masking it. The outer deadline and explicit elapsed-time checks reject
cancel-suppressing/no-yield late ports before publication. Trusted synchronous
ports cannot be forcibly preempted. Fresh access checks are point-in-time and
cannot atomically fence a remote source policy change with publication.

## Evidence and pending gates

Baseline checkout: `894ae93` (3,452 collected tests). New coverage: **83 cases**
(13 contracts, 31 unit, 39 integration). The focused Phase 6 plus architecture
command passes **200 cases**. Mapping and full validation appear in the
[test plan](test-plan.md).

Full local validation: **3,534 passed, 1 skipped**; Ruff lint/format, strict mypy
**147 source files**, and `uv build` pass. The existing built-container acceptance
test is skipped because `STAGING_TEST_IMAGE` is unset. Wheel/sdist source and test/
documentation payloads match the checkout; the smoke also passes from the wheel
outside the checkout. It records one scripted fake call, 600 configured tokens,
USD 0.0002 and zero pending reservations, not measured real repair usage or quality.

Tests cover exact repair/no oracle leak, limits/repeated output, unavailable and
untrusted evidence stopping, retained budget across invocations, pre-dispatch
denial/revoke/refund, accepted-call error/unknown/overrun/cancel accounting, stale
references, forged reports/results, final release checks, actual cancellation,
typed/unknown cancellation races and late source/repair replies.

Real repair-provider compatibility, tokenizer/billing bounds, production auth/
oracle/data policy, durable/distributed budgets, recovery/idempotency, worker/API
task-state integration, semantic/artifact/PDF verification, the 120-task held-out
dataset and full Phase 6/S08/FR-08/G5/E2E/AT/BEN acceptance remain pending. This
offline task does not change prior live acceptance: [local Compose smoke and
rollback](local-compose-acceptance.md) remain separately recorded. The P6-02
composition makes no Docker daemon/Ollama connection and executes no submitted code.
All 18 sandbox isolation
scenarios retain their existing NOT_RUN status.

See [ADR 0017](adr/0017-bounded-summary-repair.md).
