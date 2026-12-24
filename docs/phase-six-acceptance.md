# Phase 6 offline failure/regression review — P6-04

Baseline: `e181de5`, P6-01–03 with **3,617 passing tests and one existing opt-in
image skip**. P6-04 reviews structured-summary verification, bounded fake repair
and public conformance evaluation. It introduces no production composition,
service, transport or live model/runtime capability.

**Outcome: PASS OFFLINE for the named subsets below.** Full Phase 6/S08/FR-08/G5,
full EVAL-01–05, E2E-04/10 and AT/BEN acceptance remain **NOT ACCEPTED / PENDING**.
Existing [local Compose acceptance](local-compose-acceptance.md) and other local
live evidence remain separate and unchanged; this review does not reopen or
extend them. No coverage percentage or production security certification is claimed.

## Reproduced gaps and corrections

The new [regression file](../tests/integration/test_phase_six_regressions.py) adds
**34 cases**. **Twenty-one failed on the baseline before fixes**; thirteen more
admission, error and compatibility controls complete the reviewed boundaries.
Existing fixture/oracle bytes, pinned dataset/config, prior tests/oracles, protocol
fields/versions, limits and disabled real repair/task-publication paths are unchanged.

| Reproduced gap | Correction / evidence |
| --- | --- |
| Repair's final result validation can finish after the shared deadline, or request cancellation just before returning | Check elapsed deadline and pending cancellation after final result validation, including initial-pass and repaired terminal paths; no caller publication |
| Evaluation's final external report reader can finish after run deadline, or request cancellation before returning | Check again after reading the completed report; finally guard preserves cancellation even when final validation throws |
| A saved repair result can claim that repair continued past untrusted source/evidence checks or repeated failed output | One shared repairability rule governs requests, loop and reader; intermediate history must be repairable and have unique candidate hashes |
| A later fake reply aliases a prior receipt or changes ledger scope/budget/revision | Admit each reply before re-verifying or attempting another call; ledger identity/scope/budget stay fixed, revision advances and receipts remain unique |
| Individually valid later accounting does not cover all repair calls so far | Require cumulative call/token/USD coverage at admission, alongside the existing final reader; reject before another dispatch |
| Malformed evaluation envelope includes independently valid incurred usage | Normalize usage separately from report validation; retain known/partial measurements while the row remains INVALID_OBSERVATION and failed |

The thirteen additional cases include local fake-provider/residency and cumulative
accounting rejection, valid zero/missing/invalid usage handling, cancellation with
a failing final reader, and a shared-task accounting compatibility control. That
control permits global charged tokens/USD to decrease when other accepted work
settles unused capacity. Budget identity and cumulative local receipt coverage
remain mandatory; global charged capacity is not incorrectly forced to increase.

Only three production modules change: core repair consistency, evaluation repair
admission/release, and evaluation runner accounting/release. The P6-01 verifier,
apps/provider wiring, live demo, conversations and existing gateway ledger stay
unchanged. Pure metadata validation is not proof that arbitrary hostile ports
honor their contract or that supplied receipts are authentic.

## Implemented-scope acceptance matrix

PASS OFFLINE refers only to the environment and capability in that row. It does
not close the complete catalogue item, real acceptance gate or overall phase.

| Area / plan | Reviewed evidence | Outcome / limit |
| --- | --- | --- |
| P6-01 / EVAL-01 schema | Strict bounded JSON, complete explicit provenance, unsupported claims/judge votes rejected; malformed/duplicate/nonfinite output tests | PASS OFFLINE structured BNPL currency-summary shape; no arbitrary prose/schema/artifact verification |
| P6-01 / EVAL-01 numerical | Independent fixed BNPL oracle, exact per-currency rows/amount/flagged totals, separate EUR/USD and zero/unknown distinctions | PASS OFFLINE integer minor units; no FX, prediction calibration, semantic truth or real BNPL mapping |
| P6-01 / EVAL-01 authority | Principal/source/query pins, current synthetic source checks before comparison/release, revoke/foreign reference tests | PASS OFFLINE fake authority; production identity/source ACL and atomic remote publication pending |
| P6-01 / missing evidence | FAILED or INCOMPLETE prevents a passed verdict; no judge override or invented numeric zero | PASS OFFLINE summary checks only; no harness TaskState publication integration |
| P6-02 / EVAL-02 repair | Verify → one explicit fake call → reverify; bounded attempts, repeated-output stop, no repair for missing/untrusted evidence | PASS OFFLINE scripted corrections; real model repair quality and full EVAL-02 not accepted |
| P6-02 / current dispatch authority | Existing source/repair/routing/dispatch checks before reservation/call and after completion; revoke tests | PASS OFFLINE one local fake target; no real repair SDK/fallback or external authority |
| P6-02 / budget and failures | Existing retained gateway ledger, reserve/settle/refund states, missing/invalid/overrun usage, provider failure/cancel/timeout tests | PASS OFFLINE same retained task ledger; no durable/distributed recovery, idempotency or live billing guarantee |
| P6-03 / EVAL-03 data | Frozen 16-case public dev fixture, raw/canonical pins, independent expected labels, duplicate/input/family/source-content guards | PASS OFFLINE declared structural leakage checks; no 120-task dataset or unseen held-out acceptance |
| P6-03 / EVAL-04 metrics | Separate report/denial counts, failed/timeout cases retained, zero denominator→null, missing/error usage retained, false acceptances counted | PASS OFFLINE conformance denominators; not financial-answer accuracy, model quality or live savings |
| P6-03 / EVAL-05 provenance | Actual source/Git metadata, repeatable evidence hash, ordered rows, report binding, external dataset/config reader and CLI/wheel checks | PASS OFFLINE reproducibility/consistency; not authenticity, representative benchmarking or full task evaluation |
| P6-04 / release boundary | Final repair decode and final evaluation reader deadline/cancel races; no result reaches caller before guard | PASS OFFLINE cooperative event loop and trusted bounded processing; no hard process preemption |
| P6-04 / repair history | Shared repairability, no continuation past unsafe evidence/repeated failed output, distinct receipts and retained ledger/budget identity | PASS OFFLINE internal history consistency; not signed receipts or complete distributed audit |
| P6-04 / incurred usage | Malformed observation keeps independently valid known/partial/zero usage; invalid/missing usage stays unknown and cannot pass the case | PASS OFFLINE injected observations; arbitrary live measurements still require trusted adapters |
| P6-04 / concurrent accounting control | Other accepted task work may refund unused capacity without invalidating local repair history | PASS OFFLINE local ledger semantics; distributed ownership/transactions remain pending |

## Commands and proof limits

The focused Phase 6 plus architecture command exercises **317 cases**: 104
verification, 83 repair, 83 conformance evaluation, 34 review and thirteen
architecture cases. Counts are regression evidence, not a benchmark or coverage rate.

Full local validation: **3,651 passed, 1 skipped**; Ruff lint/format and strict
mypy **151 source files** pass. The existing built-container acceptance test is
skipped because `STAGING_TEST_IMAGE` is unset. `uv build` and all three smoke
compositions pass from the wheel outside the checkout. Changed wheel sources and
sdist regression/matrix/ADR/diagram payloads match the checkout. The original
fixture/oracle/dataset/config and sandbox files remain unchanged; XML checks cover
page/cell IDs, edges and bounds, with historical pages 07–39 preserved. No visual
renderer was run.

```powershell
uv run ruff check .
uv run ruff format --check .
uv run mypy aegis apps
uv run pytest -q
uv run pytest -q tests/integration/test_phase_six_regressions.py
uv run python -m apps.verification_smoke
uv run python -m apps.summary_repair_smoke
uv run python -m apps.summary_eval
```

The P6-01 smoke checks valid/incorrect/unavailable/revoked synthetic summaries.
The repair smoke uses a scripted correction and one configured fake call. The
conformance smoke matches sixteen known public labels, including rejections and
denials. None measures real model reasoning, financial answer quality or savings.

Injected final validators/virtual elapsed time exercise local release boundaries;
they are not power-loss, remote-storage or production crash-recovery evidence.
Current source checks remain point-in-time, not atomic remote revocation. Trusted
synchronous ports cannot be forcibly preempted. Saved verification/repair results
need fresh authorization/re-verification on reuse; an evaluation report is a
historical conformance artifact, not a task success or permission credential.
Callers retain the local ledger on exceptions/cancellation; optional exception
usage is not an aggregate repair-run accounting report.

## Gates that remain pending

| Gate | Status / missing evidence |
| --- | --- |
| Full Phase 6 / S08 / FR-08 / G5 | NOT ACCEPTED: current work covers named synthetic summary subsets only |
| 120-task / 80–40 dev-held-out dataset | PENDING: representative independently reviewed data and frozen unseen exposure controls |
| Full task/repair evaluation and B0–B3/ablations | PENDING: common execution conditions, complete task oracles and paired measured runs |
| Real repair-provider/tokenizer/billing bounds | PENDING: actual adapter/model compatibility, faithful incurred usage and reservation guarantees |
| Production identity/source/oracle authority | PENDING: authenticated freshness, real ACL/mapping and endpoint/data policy validation |
| Semantic/document citation/artifact/PDF checks | PENDING: grounded interpretation, human rubrics and actual artifact integrity/publication evidence |
| Durable/distributed worker, budget and recovery | PENDING: task-state integration, restart/resume, idempotency, cancellation and operation ownership |
| E2E-04/10, AT and BEN quality/cost/latency | NOT ACCEPTED / UNMEASURED by this review; synthetic conformance does not close them |
| Real BNPL/schema/read-only credentials | PENDING: original external integration/auth/SELECT-only evidence unchanged |
| Full sandbox isolation / G3 | NOT ACCEPTED: unchanged profile and all eighteen isolation scenarios NOT_RUN |

No Docker daemon/Ollama connection or submitted code execution was added or used
by the reviewed compositions. Existing opt-in/live acceptance stays recorded
separately. See [ADR 0019](adr/0019-phase-six-failure-review.md) and
[scope checklist](scope-checklist.md).
