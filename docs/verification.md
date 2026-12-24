# P6-01 deterministic structured-summary verification

P6-04 records the [Phase 6 offline acceptance review](phase-six-acceptance.md).
The verifier itself and pinned fixtures remain unchanged. Full Phase 6/G5 and
real/semantic/task-publication gates stay pending.

P6-02 adds a separate [bounded fake repair composition](summary-repair.md), reusing
this verifier unchanged. Counts and no-repair limits below describe P6-01.
Real repair/task publication and full G5 remain pending; prior local live/Compose
acceptance is recorded separately and is unchanged by this offline task.

P6-01 is the first local Phase 6 task breakdown from S08/FR-08 and EVAL-01/02/05.
It adds shared verification contracts and a bounded deterministic checker for
**synthetic BNPL per-currency summaries**. It does not complete the evaluation
framework, financial analysis, task publication or the G5 gate.

```powershell
uv run python -m apps.verification_smoke
uv run pytest -q tests/contracts/test_verification_contracts.py tests/unit/evaluation/test_verification.py tests/integration/test_summary_verification.py tests/unit/test_architecture.py
```

The smoke obtains an actual summary through the existing synthetic read-only MCP
gateway and compares it to the original independent
[fixed oracle](../fixtures/bnpl/oracles_v1.json). The oracle's pinned SHA-256 is
`5f1b74e0fe21b212d66b9b841876f1b6fdb76e2d88e15241ba0852167b2dc3a8`.
The original fixture/oracle is unchanged and packaged for wheel execution. It is
public synthetic test data, not held-out data or model-quality evidence.

## Contracts and authority

| Component | Responsibility |
| --- | --- |
| [core verification contracts](../aegis/core/verification.py) | Scope, candidate, independent reference, mandatory checks, report and bounded config |
| [DeterministicSummaryVerifier](../aegis/evaluation/verification.py) | Revalidate scope/reference, compare structured claims, preserve cancellation/deadline and produce a sanitized report |
| `SummaryReferenceSource` | Resolve a trusted oracle without candidate access; check current identity, exact source/query pins and revision before/after comparison |
| [synthetic reference adapter](../apps/adapters/verification.py) | Explicit single-principal/task/query grant, current revoke control; no production identity service or storage |
| [smoke composition](../apps/verification_smoke.py) | Assemble the independent fixed oracle and actual synthetic MCP producer; no provider/network/model call |

Scope binds a task, tenant/snapshot, exact time interval, schema/manifest/data/model
pins and `group_by=currency`. Day-grouped or mismatched snapshot queries are
unsupported. Amounts are integer minor units, separated by currency; no floating
point tolerance, currency conversion or score-as-default-probability inference.

The domain checks matching tenant and explicit `verification:read` scope before
source resolution. The source must authorize the full identity and resource.
The fake adapter matches the exact configured principal (including roles, scopes
and policy version) and scope; changing to Admin does not bypass that grant.
Production roots must authenticate identity and independently validate source pins.

References contain an oracle version, current revision, principal hash, exact
scope and expected structured summary/evidence. They are resolved without receiving
the candidate. Missing, malformed or foreign reference metadata fails safely;
there is no fallback to an old oracle. Checksums detect inconsistency and are not
proof of authenticity or an authorization mechanism.

## Mandatory checks and outcomes

Every report includes these nine ordered checks exactly once:

| Check | Assertion |
| --- | --- |
| SCHEMA | Strict bounded JSON and typed summary, unique evidence IDs, no extra prose/judge/verified/artifact field |
| SCOPE | Tenant, snapshot, time interval and grouping match the trusted request |
| PROVENANCE | Exact source/schema/manifest/data/model pins; every candidate provenance field explicitly supplied |
| EVIDENCE | Exact independent evidence references, including source, version and checksum; no omission/extra/forged reference |
| COMPLETENESS | Both candidate and reference explicitly complete |
| ROWS | Matched rows and transaction counts in each currency equal independent values |
| CURRENCIES | Exact currency set; group order does not change meaning |
| AMOUNTS | Exact amount in each currency, without mixing currencies |
| FLAGGED | Exact flagged count and flagged amount per currency |

The existing MCP provenance DTO has version defaults. This candidate boundary
additionally requires explicit provenance fields; omitted schema/manifest version
cannot inherit a trusted pin. The existing MCP DTO and old producers are unchanged.

Any FAIL produces `FAILED`; otherwise any UNKNOWN produces `INCOMPLETE`; only all
nine PASS checks produce `PASSED`. Malformed output is a counted SCHEMA failure,
with other claims UNKNOWN. Missing/unavailable data keeps numeric checks UNKNOWN;
it never becomes zero or a verified answer. A complete empty summary with an
independent complete empty oracle is valid. Expected missing data still requires
real provenance and evidence. LLM judge votes cannot enter or override these checks.

Reports contain versions, hashes, revision, statuses and check names, without raw
candidate/expected data, exception strings or source text. Repeated identical bytes
and pins produce the same report hash; different serialization may change the
candidate hash even when the numeric result matches. The reader validates check
coverage/order, status consistency, unknown numeric checks and the payload hash.
It cannot authenticate a report or replace a fresh verifier call.

## Bounds and failures

Candidate input defaults to 32,768 characters (configured ceiling 131,072); source
resolution and checking share a five-second default deadline (ceiling 180 seconds).
No fence stripping, repair, retry, alternate source or producer dispatch occurs.
Unknown source exceptions map to safe PROVIDER_UNAVAILABLE; known typed failures
propagate. Invalid reference binding raises VERIFICATION_FAILED. Oversized input
raises BUDGET_EXCEEDED before a source read. Invalid text/Unicode raises INVALID_INPUT.

Actual task cancellation propagates into an active source await. Finally guards
preserve pending cancellation even when resolve/check throws another error. Expiry
and elapsed-time checks reject replies from a cancellation-suppressing or no-yield
late port. Synchronous ports remain trusted/bounded; this is not hard preemption
of a blocked thread/process. Current access is rechecked before comparison and
before report release. These are point-in-time checks, not an atomic transaction
with a remote policy service. Saved reports must be freshly reverified on reuse.

## Evidence and pending gates

Baseline `c875c14`: 2,935 tests. **104 new cases**: 28 contract, 59 verifier unit,
17 integration. Together with 13 existing architecture checks, **117 focused cases
pass**; strict mypy checks 124 source files. Test-plan mappings and full-suite
validation are recorded in [the test plan](test-plan.md).
The full local suite has **3,039 passing tests**; Ruff lint/format and strict mypy
pass. This accepts the named offline subset only.

Integration compares actual A/S1, A/S2 (separate EUR/USD) and B/S1 MCP summaries to
independent values. Negative cases cover plausible wrong numbers, omitted metadata,
forged evidence, identity changes, pre/final revoke, source failures, malformed JSON,
timeout, actual cancellation, late replies and report tampering. No quality, saving,
Recall, safety-rate or coverage percentage is inferred from these case counts.

P6-01 accepts only this offline EVAL-01 structured-summary subset and fail/unknown
publication semantics. EVAL-02 bounded repair and task-state integration remain
pending. The 120-case/80–40 dataset, held-out isolation, full task evaluation runner/
metrics, B0–B3/ablations, semantic/document-citation/artifact/PDF verification and
human/LLM rubrics remain pending. Production auth/oracle adapters, live BNPL/schema/
read-only credentials, provider/Ollama, durable worker/recovery, Redis/distributed
budget and all real G3/G4/G5/E2E/AT/BEN gates remain open. All 18 sandbox isolation
scenarios remain NOT_RUN. No Docker connection or submitted code execution occurred.

See [ADR 0016](adr/0016-deterministic-summary-verification.md).
