# Phase 2 offline regression review — P2-07

This document retains the historical P2-07 snapshot. For current Phase 3 MCP,
synthetic BNPL and local-ref evidence, see the [Phase 3 review](phase-three-acceptance.md).

Review date: **18 December 2026**. Baseline: **1cc2889**, P2-01–06 with 1,149
passing tests. P2-07 is a repository-local regression/acceptance review, not an
additional product service or a claim of full Phase 2/M03/M08 acceptance.

**Outcome:** the implemented offline foundation passes its current regression
checks. Live inference, representative/held-out relevance, semantic/numerical
verification and production identity/storage/integration gates remain open.
G2 covers Phase 2 **and Phase 3**; MCP/read-only integration has not started and
G2 is not passed by these tests.

## Implemented-scope acceptance matrix

PASS OFFLINE applies only to the capability and environment named in its row.

| Area / requirement | Scope tested | Evidence | Status / boundary |
| --- | --- | --- | --- |
| P2-01 / RAG-01 | UTF-8 text/Markdown, deterministic chunks/checksums, immutable versions, atomic duplicate publication, authorized ingest | Ingestion unit/integration and golden fixtures | PASS OFFLINE; no PDF/OCR, loader, persistent DB or ingestion service |
| P2-02 / RAG-03/04 | Trusted principal/read scope, tenant, current role/user grants, explicit half-open date, ambiguity exclusion before body access | Retrieval contracts/integration | PASS OFFLINE; no external identity/session authority |
| P2-03 / RAG-02/03/06 | Lexical/cosine RRF, explicit tenant/model route, exact-space vectors, bounded batches/calls/deadline, vector cache isolation and async fences | Embedding contract tests, hybrid integration | PASS OFFLINE with fake/HTTP MockTransport; no live model or ANN scaling claim |
| P2-04 / RAG-03/05/06 | Canonical batch reads, local rerank, bounded intact-source context, PARTIAL/ABSTAIN and point-of-use materialization | Context unit/integration/CLI | PASS OFFLINE; character budget is not a model-token/USD reservation |
| P2-05 / EVAL-01/03/04/05 subset | Pinned 16-case public dev set, independent permission/split oracles, macro Recall@5 with failed cases retained, nullable usage/provenance | Evaluation unit/integration/CLI | PASS OFFLINE fixture wiring; no blind held-out or learned quality acceptance |
| P2-06 / RAG-05/06 subset | Strict quote-only draft, context pin, exact absolute spans/citations, saved-result publication checks | Answer unit/integration/CLI | PASS OFFLINE exact-source fidelity; no free-form truth/relevance/conflict/numerical verdict |
| P2-07 / cross-module chain | Native Ollama embedding wire adapter → hybrid → context → fake structured draft → excerpt publication | `tests/integration/test_phase_two_pipeline.py` | PASS OFFLINE MockTransport/fake composition; no production generation controller |
| Failure/cancellation | Second embedding timeout/invalid vectors/revocation, cache rollback, no later-stage dispatch, cancellation, regrant requires new bindings | Hybrid/context/answer suites + pipeline regression | PASS OFFLINE; already dispatched/returned bytes cannot be recalled |
| Corruption and persisted report integrity | Memory headers vs decoded payload, report digest, counts/metrics/usage/IDs vs case rows | New unit regressions | PASS OFFLINE internal consistency; public hashes are not signatures |
| Packaging/module boundaries | Ruff, strict mypy, full pytest, wheel/sdist contents, packaged eval data and smokes outside checkout, domain import guard | Local commands below | PASS OFFLINE; no remote CI or coverage percentage inferred |

## Review findings and bounded fixes

The first run of **34 new regression assertions** failed against the pre-review
implementation. These were combinations of four boundary issues, not 34 separate
production incidents. The fixes retain valid API behavior and frozen fixture pins:

1. **Configuration defaults:** prepare_document and DocumentIngestor used a truthy
   fallback; invalid False/0/empty string/list could become default configuration.
   Only None now selects defaults. Invalid falsey fake usage likewise fails instead
   of becoming a scripted measurement. An empty valid configuration mapping still
   follows the existing contract's default-field semantics.
2. **Validated fake model:** FakeEmbeddingProvider validated a model but then read
   dimensions from the original object. A valid mapping could raise AttributeError.
   All dimension checks now use the validated model snapshot.
3. **In-memory read integrity:** body decoding already checked prepared content and
   metadata but omitted the new fingerprint/chunk-count headers. Decoded payloads
   must now agree with both headers before content is returned or ranked. Header
   caps still reject oversized snapshots before decoding.
4. **Report read integrity:** serialized reports checked pass counts but did not
   recompute their digest or compare all metric/usage fields with recorded rows.
   Validation now checks the canonical digest, matching unique case order across
   variants, recall/empty/error/safety counts and nullable usage totals. Case rows
   must agree with their kind/failure labels and cannot claim more than five hits
   for Recall@5. Rehashing inconsistent summary data does not make it valid.

No retrieval formula, dataset relevance label, vector script, policy bypass,
automatic retry, provider default, dependency or live-call path was added. The
existing canonical dataset pin remains:
`94f8517de4dc4c9cae615c71047c5bfcec37253a6d4998a514daaa1e70efdcf2`.

Report validation checks **internal consistency**, not authenticity of observations.
It cannot detect a coherently rewritten dataset/entire report or a case omitted
from every variant without checking the external pinned dataset and re-running.
Reported source/model/policy provenance remains a reproducibility reference, not
a signature or authority to access data. No stronger report-signing guarantee is claimed.

## Cross-module failure evidence

The native embedding adapter is exercised through HTTPX MockTransport with explicit
model/dimensions/truncate=false. Every posted input must be the authorized public
chunk or query; private, foreign, expired and future canaries cannot reach it.
The valid path preserves the canonical citation through context and excerpt release.

Second-call timeouts, zero vectors or grant revocation retain the two attempted
embedding calls, publish no newly computed vector cache and dispatch no generation.
Cancellation after document embedding propagates without a result/cache commit.
The injected client remains caller-owned. Regranting access permits a fresh context
and authorized vector reuse, but old context and saved-result revision bindings
remain stale even when source text/context hash is identical.

## Reproducible local checks

```powershell
uv run ruff check .
uv run ruff format --check .
uv run mypy aegis apps
uv run pytest -q
uv build

# Focused review suite:
uv run pytest -q tests/unit/rag/test_phase_two_regressions.py tests/unit/evaluation/test_report_regressions.py tests/integration/test_phase_two_pipeline.py
```

Observed full-suite result: **1,193 tests passed**, including **44 P2-07 additions**.
The focused review suite has 44 cases. Ruff lint/format and strict mypy pass.
Build/wheel/sdist and local documentation/diagram checks are recorded separately;
draw.io XML/IDs/edge references/page bounds are checked without a visual renderer.
This is not a coverage, speed, latency, cost-savings or security-certification result.

```powershell
uv run python -m apps.rag_smoke
uv run python -m apps.retrieval_smoke
uv run python -m apps.hybrid_smoke
uv run python -m apps.context_smoke
uv run python -m apps.answer_smoke
uv run python -m apps.retrieval_eval

# Expected exit 1, complete 48-row report: the known lexical synonym miss remains.
uv run python -m apps.retrieval_eval --systems lexical hybrid hybrid-context
```

The public synthetic comparison remains lexical 15/16, hybrid 16/16 and
hybrid-context 16/16 strict cases. These scripted-vector outcomes demonstrate
fixture/composition behavior only. The lexical miss is not relabeled or omitted.
Generated local evidence belongs in ignored `evals/runs/`, excluded from packages.

## Open gates and next work

| Gate | Current status | Evidence needed to close |
| --- | --- | --- |
| Live Ollama generation + embeddings, installed model/revision/dimensions | NOT RUN — deferred by user | Explicit bounded real-provider runs and actual model/environment manifest |
| Learned embedding/reranker quality and real Recall@5 target | NOT ACCEPTED | Representative reviewed labels, frozen dev/held-out protocol, measured runs; current 16 public dev cases are insufficient |
| Semantic relevance/grounding/conflicts and BNPL numerical verification | NOT IMPLEMENTED | Typed/verifiable domain oracles and failure cases; exact quote equality is not a substitute |
| Real task tokens/USD reservation, retries/fallback and full publication workflow | NOT IMPLEMENTED for RAG generation | Authorized routes, measured per-attempt usage, task-wide reservation and publication policy |
| External authentication/session revocation, durable storage/distributed ordering | NOT IMPLEMENTED | Identity authority and durable adapters/integration tests; current principal is trusted caller input |
| MCP discovery/typed tools/read-only resource access (G2) | PLANNED Phase 3 | Bounded allowlisted gateway, per-invocation authorization/schema/pin tests before real data access |
| API/worker/MinimalHarness RAG integration and broad E2E acceptance | PLANNED | Explicit composition, cancellation/recovery/publication checks and acceptance scenarios |

The reviewed foundation is ready for the next isolated **Phase 3 MCP contracts and
fake read-only gateway** task. This permits continued coding/testing, not acceptance
of the open gates or authorization to connect to real BNPL systems. M03/M08, full
Phase 2 and G2 remain partial/open until their stated evidence exists.
