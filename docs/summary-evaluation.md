# P6-03 versioned summary-verifier conformance evaluation

P6-04 [offline review](phase-six-acceptance.md) adds final-reader deadline/cancel
guards and preserves independently valid incurred usage even when an observation
envelope is malformed. Such rows still fail; invalid/missing usage stays unknown.
Pinned dataset/config and historical P6-03 counts below remain unchanged.

P6-03 implements an offline EVAL-03/04/05 subset over the existing P6-01
deterministic verifier. It adds a **public synthetic dev dataset**, pinned config,
one-system evaluation runner and checked report reader. This is verifier
conformance testing, not full task evaluation, model generation/repair quality,
a blind held-out benchmark or completion of Phase 6/G5.

```powershell
uv run python -m apps.summary_eval
uv run pytest -q tests/contracts/test_summary_eval_contracts.py tests/unit/evaluation/test_summary_datasets.py tests/unit/evaluation/test_summary_runner.py tests/integration/test_summary_evaluation.py
# Expected safe error / exit 2: no held-out split is supplied.
uv run python -m apps.summary_eval --split held_out
```

The app prints a sanitized JSON report. Exit 0 means every expected conformance
outcome matches, exit 1 means at least one mismatch, and exit 2 means invalid
inputs/configuration, absent split or aborted run. Optional `--dataset` and
`--config` select explicitly trusted local inputs; their semantic hashes and
supported composition version must still agree. No network, model, Docker daemon
or submitted code is used by this composition. Existing live demo/conversation/
Compose paths and their acceptance evidence remain unchanged.

## Versioned data and independent labels

| Input | Pin / meaning |
| --- | --- |
| [Dataset](../evals/datasets/summary_smoke_v1.json) | Canonical typed SHA-256 `1e51f07543cbd5c5580f61ba07f92d3163102a327ff13e2eba9b6a810c5778d1` |
| Dataset file bytes | SHA-256 `fd6418de9cfb07de7013008fdeddcb84eb33d5a106e6d50221ec52a7ff70984a` |
| [Config](../evals/configs/summary_smoke_v1.json) | Byte SHA-256 `fa233f93f1ed69b56e32b147080837a28b09c26224176dbd01c5a20852ea4ff7`; semantic dataset hash, system version and bounded limits |
| Independent numeric reference | Original [BNPL oracle](../fixtures/bnpl/oracles_v1.json) and existing synthetic snapshot pins; original fixtures/oracles unchanged |

The fixture contains three scoped authorities (A/S1, A/S2, B/S1) and sixteen dev
cases: three valid summaries, ten expected deterministic rejections, one expected
INCOMPLETE and two expected FORBIDDEN outcomes. Every report case declares all
nine expected checks independently; the runner never relabels a failed case or
uses verifier output to generate expected labels. Oracle/default input changes
require a reviewed new fixture/config version and corresponding pins.

| Cases | Declared expected check behavior |
| --- | --- |
| valid-a-s1, valid-a-s2-currencies, valid-b-s1 | All nine PASS; A/S2 keeps EUR/USD separate |
| wrong-amount, wrong-rows, wrong-flag-count | Corresponding numeric check FAIL |
| wrong-currency | Currency and per-currency counts/amount/flagged comparisons FAIL |
| wrong-source-pin, wrong-snapshot | PROVENANCE, or SCOPE + PROVENANCE, FAIL |
| missing-evidence | EVIDENCE FAIL |
| unavailable-amount | Completeness and numeric checks UNKNOWN; INCOMPLETE |
| malformed-json, duplicate-json-key, boolean-amount | SCHEMA FAIL; other checks UNKNOWN |
| viewer-denied, missing-scope-denied | FORBIDDEN without report data |

Dataset validation rejects duplicate case/reference IDs, duplicate authority
scopes, unresolved/unused references, foreign input scope, incorrectly pinned or
ungranted authorities and expected-denial contradictions. Equivalent JSON/input
serialization or reordered identity sets cannot create a duplicate trial under
another case/task name. Normalized family and identical source-content checksum
cannot cross splits, including task/snapshot aliases. These guards detect declared
identity/content leakage, not paraphrase similarity, unseen exposure or independent
human labeling quality. The shipped data has **no held-out cases**; tests of split
guards do not create or accept a held-out dataset.

## Boundaries and execution

[Core contracts](../aegis/core/summary_evaluation.py) define dataset, oracle-free
input, report/error observation, case pins, manifest, rows and metrics. Domain
[dataset validation](../aegis/evaluation/summary_datasets.py) and
[runner/reader](../aegis/evaluation/summary_runner.py) depend only on core and their
own package. [Apps](../apps/summary_eval.py) owns resource loading, actual source/
Git provenance and the fixture authority/verifier composition.

The evaluated system receives only `scope`, `principal`, and `candidate`. Case ID,
family, split and expected verification status/checks/errors never enter that
input. The actual verifier necessarily uses the independent authorized numerical
reference through its source port; these trusted references are distinct from
the conformance case's expected outcome labels. A fresh fake authority/verifier
is composed per trial so source state does not leak across cases.

Default config limits are 32 trials, five seconds per case and thirty seconds for
the run. Core dataset bounds are 32 authorities and 256 cases. Limits and dataset
pins are checked before any system call. Case exceptions, timeouts and malformed
observations produce failed rows that stay in the denominator. A shared run
deadline aborts with a typed error and produces no completed report from a prefix.
Cancellation propagates into the active await; pending cancel survives concurrent
typed/unknown errors. Expiry/elapsed checks reject no-yield or cancellation-
suppressing late case replies. Trusted blocking code is not forcibly preempted.
There is no retry, repair, provider dispatch, persistent state or task publication.

## Reports and metric meaning

Reports preserve each planned case in order, its independent expected metadata,
actual check report or safe error, mandatory mismatch tags and verdict. A PASSED
verification report must also match scope, principal, candidate, reference and
revision pins. Always-PASS systems and rebound foreign reports cannot suppress
status/check failures or false-acceptance counts.

Metrics include total/passed/failed cases, report and denial numerators/
denominators, corresponding nullable accuracies, false acceptances, unknown-usage
case count and aggregated usage. Zero denominators produce `null`; missing usage
remains unknown, including error rows. Known error usage is retained. Fixed Decimal
arithmetic sums USD. The actual no-model/no-tool composition records zero calls;
this is not a measured saving or a budget guarantee for arbitrary injected systems.

The observed default smoke matches **16/16 conformance labels**, with 14 report
cases, two correct denials and zero false acceptances. It tests rejection behavior;
it does not mean sixteen correct financial answers, a real model accuracy of 100%,
or acceptance of the project's numeric-quality target.

The manifest records actual run ID/time, source/Git provenance, dataset/config/
system versions and ordered input/oracle/report-binding pins. Repeated unchanged
evidence has the same report hash; run ID/time are excluded from that comparison.
No raw candidate, numerical gold, principal object or exception string is returned.
The internal reader checks row order, oracle hashes, mandatory failures, metrics,
nullable usage and digest. `validate_summary_report(report, dataset, config)` also
checks the external pinned plan: dropping rows **and** plan entries while rehashing
cannot pass it. Neither reader authenticates a producer or proves oracle truth;
saved reports must be checked against independently trusted inputs and provenance.

`uv build` and wheel smoke outside the checkout pass. The wheel includes the
exact reviewed dataset/config bytes; source/test/docs payloads match the checkout.
Two unchanged wheel runs retain the same evidence hash, and absent held-out input
still produces safe INVALID_INPUT / exit 2. No live acceptance is inferred.

## Validation and remaining gates

Baseline: `6b6e56e`, 3,534 passing tests plus one existing opt-in image skip.
P6-03 adds **83 tests** (32 contracts, 39 unit, 12 integration); with thirteen
architecture checks the focused suite has **96 passing tests**. Tests cover pins,
negative labels, leakage aliases, missing splits, false acceptance, unknown usage,
malformed/foreign observations, timeout/cancellation and rehashed report tampering.

Full local checks: **3,617 passed, 1 skipped**; Ruff lint/format, strict mypy
**151 source files**, build and wheel smoke pass. The existing built-container
test requires `STAGING_TEST_IMAGE` and remains skipped; P6-03 adds no live acceptance.

The larger 120-task/80–40 dev/held-out dataset, full task and repair evaluation,
B0–B3/ablations, human/semantic/artifact/PDF checks, representative model runs,
production auth/data/oracle, durable worker/budget/recovery and full S08/FR-08/
Phase 6/G5/E2E/AT/BEN gates remain pending. Existing local live/Compose acceptance
is recorded separately; P6-03 does not reopen or extend it. All eighteen sandbox
isolation scenarios retain NOT_RUN. See [ADR 0018](adr/0018-summary-conformance-evaluation.md).
