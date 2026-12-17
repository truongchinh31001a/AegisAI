# Local reranking and bounded context — P2-04

P2-04 is the repository-local next step for Module 03 / FR-03 and Phase 2.
It adds a local reranking port/baseline, canonical batch evidence reads and a
bounded ContextBuilder. Ingestion, lexical/hybrid search and citation identities
are preserved. This is a context-selection foundation, not a verified-answer service.

```powershell
uv run python -m apps.context_smoke
```

The CLI composes synthetic hybrid retrieval, local reranking, a one-source context
limit and **FakeLLMProvider**. It materializes fresh authorized context immediately
before the fake generation call, then revokes access and demonstrates denial of
the saved bundle. It prints counts, state/hash/provenance, not source or answer text.
No network, installed model, settings, keys or database is needed. The scripted
answer and vectors do not measure grounding, semantic quality or Recall@5.

## Ports and module boundaries

`aegis.core.context` defines EvidenceSource, EvidenceRead, AuthorizedEvidence,
LocalReranker, RerankRequest/Response/Score, ContextConfig/Request/Item/Bundle.
The implementation stays in `aegis.rag`: no FastAPI, application, HTTPX or model SDK
imports. `apps.context_smoke` is the explicit composition root. There is no API,
worker, MinimalHarness or production LLM pipeline wiring in this step.

LocalReranker accepts only already authorized canonical EvidenceChunks and the
query. It returns a score per **input index**, never replacement text or citations.
Every index must occur exactly once; missing/duplicate/extra/out-of-range indices,
nonfinite scores or scores outside [0,1] fail with VerificationFailedError. Output
is revalidated even for constructed/mutated DTO instances. There is no silent
fallback or retry after a reranker failure.

The first implementation, **TermCoverageReranker / local-term-coverage-v1**, scores
distinct query-term coverage using the existing NFC/casefold Unicode tokenizer:
`matched distinct terms / all distinct query terms`. Repeated terms do not inflate
scores. A query without lexical terms scores zero. ContextBuilder sorts scores
descending and preserves input/retrieval order for ties. Thus it may reorder the
RRF result using lexical coverage, with a transparent, deterministic baseline.

This is local computation, with no model/network calls or hidden usage. It is not
a learned/cross-encoder reranker or a confidence probability. `min_score=0.0` keeps
zero-coverage dense candidates by default. An application may set a stricter cutoff;
that threshold has not been tuned or accepted on a ground-truth dataset. A future
remote/model reranker needs explicit data routing, authorization and usage/budget
accounting before it can be substituted; this local-only port does not authorize it.

## Canonical sources and authorization

ContextBuilder accepts **citations**, not caller-supplied chunk text or retrieval
scores. Exact duplicate citations are removed in first-occurrence order; different
chunks remain distinct. Conflicting forged identities/checksums are not deduplicated
away or silently skipped.

InMemoryDocumentStore implements `read_evidence(citations, principal, as_of)`:

1. Validate at most 50 references, a strict aware UTC read point and current trusted
   Principal with `rag:read`.
2. Under one store lock, apply current tenant, role/user grant, effective interval
   and ambiguous-active-version rules to the **entire batch before decoding any body**.
   Admin has no bypass. If one reference is denied/unknown/inactive/ambiguous,
   fail the batch with safe ForbiddenError.
3. Decode canonical prepared documents and validate exact fingerprint/chunk/checksum.
   Integrity failures are VerificationFailedError; no partial batch is returned.
4. Return AuthorizedEvidence bound to tenant, principal fingerprint (including
   policy version), `as_of`, tenant-local revision and canonical evidence. Its
   source scores are None because this operation does not score a query.

Existing `resolve` delegates to the same locked canonical-read helper. Existing
single-citation behavior and tests remain compatible. ReadGrants overlays are still
separate from immutable ingestion metadata, and historical `as_of` cannot restore
revoked access. Effective periods remain start-inclusive/end-exclusive.

`check_evidence` re-reads canonical evidence under the same policy and compares
the whole snapshot. ContextBuilder checks before dispatching the reranker, after
its await and before returning. No store lock is held while awaiting the reranker.
Same-tenant publication or ACL changes conservatively invalidate an in-flight read;
foreign-tenant publication and identical duplicate ingest do not.

## Selection, bounds and explicit outcomes

| Control | Default | Semantics |
| --- | --- | --- |
| Input candidates | 50 | 1–50 configured cap, applied before source access and before deduplication |
| Selected sources | 8 | 1–50, cannot exceed candidate cap |
| Serialized context characters | 16,000 | 1–100,000; includes query, JSON escaping, citation/metadata/offsets/text and envelope |
| Minimum rerank score | 0.0 | Inclusive [0,1]; zero retains dense-only candidates |
| Whole build deadline | 30 seconds | >0–180; source checks, reranking and selection share one monotonic deadline |

Candidates are considered in reranked order. Keep a whole source if its addition
fits both limits, otherwise skip it and try later candidates. Never slice source
text, change its checksum or silently shorten its provenance. Labels S1, S2, … are
consecutive for the retained sources. The bundle retains exact citations, offsets,
canonical source text, original input ranks and separate rerank scores.

Budget counts **characters of the complete user message**, not tokens, UTF-8 bytes,
the developer instruction or a full conversation. This does not reserve generation
tokens/USD, prove a model context window fits, or replace task-wide budgeting.
Synchronous local reads/compute are bounded by input sizes and checked for elapsed
time after completion; the deadline does not forcibly preempt a Python thread.
Awaiting rerankers are cancellable; cancellation propagates without a bundle.

ContextBundle has three selection states, distinct from TaskState:

- **READY:** all unique candidates were retained.
- **PARTIAL:** at least one source retained, with explicit SCORE_THRESHOLD,
  SOURCE_LIMIT and/or CHAR_LIMIT omissions.
- **ABSTAIN:** no source retained; message is None, size is zero. Reasons are
  NO_SOURCES, SCORE_THRESHOLD and/or CHAR_LIMIT. Empty input does not call the reranker.

These states report selection completeness, not answer correctness or sufficiency.
Forbidden/expired/forged input refs fail closed; they are not converted to an empty
success or quietly removed. P2-06 adds [exact excerpt checks](answers.md); semantic
contradiction detection and a free-form grounded-answer verifier remain future work. An application must preserve PARTIAL caveats and avoid
generation when materialization returns None.

## Untrusted data and point-of-use materialization

Source text, titles, source references and the question are serialized as canonical
JSON into **one user ModelMessage**. They are never interpolated into system,
developer, assistant or tool messages. CONTEXT_INSTRUCTION is a separate fixed,
application-owned instruction; the smoke supplies it in the developer role.
Delimiters/role-like JSON in source text remain string data with the original hash.
This tests role/data separation, not immunity of a live model to prompt injection.

```python
from aegis.rag import ContextBuilder, TermCoverageReranker
from aegis.core.context import ContextConfig

builder = ContextBuilder(store, TermCoverageReranker(), ContextConfig())
bundle = await builder.build(
    query,
    tuple(hit.evidence.citation for hit in retrieval.hits),
    current_principal,
    as_of,
)
# Recheck immediately at the actual point of use; do not dispatch bundle.message.
data_message = builder.materialize(bundle, current_principal, as_of)
if data_message is None:
    pass  # Return abstention/partial outcome; do not call a model without evidence.
else:
    pass  # Application composes trusted instructions and an authorized generation route.
```

`materialize` revalidates the bundle/config, rechecks canonical evidence and current
scope/tenant/principal/date/revision, reconstructs the user payload and compares it
with the saved message. Changing a title/text/message and recomputing the content
hash does not turn that payload into trusted evidence. Unknown config, tampered
content and stale access fail with safe typed errors before a message is handed off.
The hash is an integrity/provenance field for the serialized payload, not a signature,
full run-manifest hash or access token. Reprs omit query, messages and evidence;
explicit bundle serialization still contains authorized content and is not telemetry.

This consistency is process-local, linearized at the store read/check. The caller
must supply fresh authenticated identity; no external session/policy authority is
implemented here. Bytes already handed off cannot be recalled, and a revocation
after the final local check is ordered after that read. Production generation routing,
post-generation publication checks and durable identity/context invalidation are
still required. The fake smoke shows one explicit composition, not full E2E acceptance.

## Evidence and remaining gates

[Test plan](test-plan.md#p2-04--local-reranking-và-bounded-context-offline) records
unit contracts, local scoring, canonical reads, exact date/version selection, no
denied-body decoding, deduplication, exact budget boundaries, malformed outputs,
tampered bundles, prompt-channel capture, revocation across awaits, timeout/cancel
and the offline CLI.

P2-05 adds [synthetic retrieval ground truth and a runner](retrieval-evaluation.md).
P2-06 adds [quote-only answer drafts and publication checks](answers.md).
Remaining: representative/held-out retrieval evaluation, learned reranker acceptance if
needed, semantic absence/conflict/grounding verification, live Ollama, durable
storage/authentication, API/worker/MinimalHarness integration, model-window/token
budgets and production publication checks. No quality, latency, cost or coverage
percentage is claimed by this implementation.
