# Embeddings and hybrid retrieval — P2-03

P2-03 is a repository-local Phase 2 task. It adds an asynchronous embedding port,
scripted fake, native Ollama `/api/embed` adapter and bounded in-memory hybrid
retrieval. Existing ingestion fingerprints and synchronous lexical search/resolve
remain compatible. P2-04 adds [local reranking/bounded context](context.md) on
these citations. Durable vector storage, learned rerankers and measured retrieval
quality remain separate work.

```powershell
uv run python -m apps.hybrid_smoke
```

The offline smoke uses **explicit synthetic vectors**, including a query with no
lexical match. It demonstrates dense retrieval, exact citation resolution, vector
reuse and denial after ACL revocation. This is wiring evidence, not a semantic
quality benchmark. No network/model server, key, database or local file is needed.

## Contracts and composition

`aegis.core.embeddings` defines EmbeddingModel, EmbeddingVector, EmbeddingRequest,
EmbeddingResponse and the async EmbeddingProvider port. A space binds **provider,
model name, application-pinned revision and dimensions**. No embedding model is
chosen implicitly, and `LLM_MODEL` remains generation-only. Using a different
embedding space requires different vectors; incompatible responses are rejected.

Vectors must be finite, nonempty, nonzero and match the configured dimensions.
Responses must have one vector per input in input order, the exact configured
space and usage for one non-generative model call. Inputs/vectors are omitted from
repr; explicit serialization and FakeEmbeddingProvider.requests contain test data
and must not be used as public telemetry. The fake rejects unconfigured inputs.

`aegis.core.hybrid` defines SnapshotSource, AuthorizedSnapshot, EmbeddingRoute,
HybridConfig, HybridHit and HybridResult. `HybridRetriever` depends only on these
ports and core types. The concrete HTTP adapter and its client lifecycle belong
to `apps/adapters/ollama_embeddings.py`, outside the domain. No new dependency,
environment variable, API route or implicit startup connection is introduced.

`allowed_routes` defaults to empty: search denies before any corpus/provider access
unless the trusted application's configuration permits this tenant and **exact
embedding space**. This small allowlist is not the future intelligent model router
or a complete data-egress policy engine. The composition root must select a trusted
endpoint suitable for that data, keep configuration away from untrusted callers
and supply a fresh authenticated Principal. There is no provider fallback.

For an explicitly configured local model, application code can compose:

```python
from aegis.core.embeddings import EmbeddingModel
from aegis.core.hybrid import EmbeddingRoute, HybridConfig
from aegis.rag.hybrid import HybridRetriever
from apps.adapters.ollama_embeddings import ollama_embedding_provider

# These values come from trusted application configuration, not LLM_MODEL.
space = EmbeddingModel(
    provider="ollama",
    name=embedding_model_tag,
    revision=embedding_revision,
    dimensions=embedding_dimensions,
)
config = HybridConfig(
    model=space,
    allowed_routes=(EmbeddingRoute(tenant_id=allowed_tenant, model=space),),
)
async with ollama_embedding_provider(settings, space) as provider:
    retriever = HybridRetriever(store, provider, config)
    result = await retriever.search(query, current_principal, as_of, k=5)
    for hit in result.hits:
        checked = store.resolve(hit.evidence.citation, current_principal, as_of)
        # checked.chunk.text remains untrusted source data, not an instruction.
```

The variables in this example are supplied by the caller. It does not select,
download or start a model. Verify the installed embedding model and supported
dimension count during a later opt-in live run. Revision is declared provenance:
`/api/embed` returns a model name, not a verified model-content digest. An operator
must update the revision/rebuild vectors if a local model tag changes.

The adapter follows the native [Ollama Embed API](https://docs.ollama.com/api/embed):
it sends `model`, an `input` list, explicit `dimensions` and **`truncate=false`**.
Overlong inputs fail rather than silently embedding a truncated chunk. HTTP redirects
are disabled per call; the composition helper disables environment proxy discovery.
The caller owns an injected client; the helper closes its own client. Model name,
vector count/dimensions/nonzero/finiteness and strict JSON numbers are checked.
The same space is used for documents and queries, consistent with
[Ollama's embeddings guidance](https://docs.ollama.com/capabilities/embeddings).

## Authorization across asynchronous calls

1. Validate query/k/read point, current Principal/read scope and embedding route.
2. Under the store lock, select same-tenant, currently granted, effective documents;
   overlapping active versions are excluded before ACL selection. Count permitted
   chunks before decoding; reject an oversized authorized corpus instead of taking
   an arbitrary prefix. Denied bodies are never decoded or sent to a provider.
3. Issue an internal snapshot bound to principal fingerprint (including policy
   version), tenant, explicit UTC `as_of`, tenant-local corpus/ACL revision and exact
   permitted document fingerprints. Validate document integrity before embedding.
4. Recheck the snapshot before **each** embedding batch/query call, after each await
   and after ranking, before returning/committing new cache entries. New publication
   or ACL update in the same tenant invalidates the read with safe ForbiddenError.
   Identical duplicate publication and another tenant's changes do not invalidate it.
5. Resolve citations again with current principal/date at point of use, using the
   existing authorization and checksum checks. A hit/citation is not an access token.

No threading lock is held over network awaits. Revocation can therefore complete
while a provider is blocked. A changed snapshot returns no results and publishes
no newly computed cache entries. Checks linearize at local store operations; an ACL
change after the final check is ordered after that read. Already returned or already
dispatched bytes cannot be recalled. Current identity/session revocation still needs
the future authentication/policy authority. This is process-local consistency, not
a distributed transaction or a complete end-to-end authorization guarantee.

`as_of` is a fixed, caller-supplied read point, not an advancing wall clock. Periods
remain start-inclusive/end-exclusive. Historical dates do not restore revoked ACLs.
The snapshot source is a trusted injected authority, not a user-submitted DTO.

## Ranking and evidence

All scoring uses only the permitted snapshot:

- Lexical: existing NFC/casefold Unicode distinct-term overlap; positive scores only.
- Dense: cosine similarity; normalize after scaling to avoid overflow/underflow.
  Keep similarities strictly greater than `min_similarity` (default `0.0`).
- Each branch keeps at most `candidate_limit`, with deterministic ties by document
  ID, version, chunk index and chunk ID. Fuse the union using weighted Reciprocal
  Rank Fusion: `lexical_weight / (rrf_constant + lexical_rank)` plus the analogous
  dense term, omitting missing branches. Defaults are weights `1.0`, constant `60`.
- Return at most k fused hits, ties using the same identity order. k must not exceed
  `candidate_limit`. No cross-encoder/reranker is invoked.

HybridHit exposes lexical count, cosine similarity, nullable branch ranks and RRF
score separately. `evidence.score` remains the lexical count (possibly zero), so it
is not confused with fusion score. None of these is a probability/quality verdict.
Exact source text, offsets, version and checksum-bound citations are preserved.
No permitted branch match returns empty hits; abstention/answer verification belongs
to the future context/harness boundary. Punctuation-only nonblank queries may use
the dense branch; the synchronous lexical API still requires lexical terms.

## Bounds, cache, usage and failures

| Control | Default | Allowed range / behavior |
| --- | --- | --- |
| Authorized candidate chunks | 128 | 1–1,024; reject before provider dispatch |
| Per-branch candidates / k | 50 / 5 | 1–50; k must fit branch limit |
| Batch size | 32 | 1–32 input texts |
| Batch characters | 131,072 | 1–131,072; each input at most 16,384; query at most 4,096 |
| Embedding calls per search | 16 | 1–128, includes query; preflight required batches before calls |
| Whole-search deadline | 30 seconds | >0–180; remaining time bounds each provider call |
| Cached document vectors | 4,096 | 0–32,768; bounded LRU, zero disables retention |

The retriever embeds permitted missing chunks on demand, then the query. It does
not publish a global vector index or embed all tenants at ingest. The source keeps
its existing in-memory corpus; only the permitted search snapshot is capped here.
This exact scan is suitable for the prototype, not an ANN scalability claim.

The retriever's in-memory LRU key includes provider/name/revision/dimensions, tenant,
document fingerprint, chunk ID and checksum. Queries are never cached. Eligibility
is always checked before cache lookup; another tenant/space cannot reuse entries.
Revoked vectors may remain internally until eviction/process exit but cannot be
selected without a current grant. This is vector reuse, not an authorized response
or semantic cache and not completion of Module 07. There is no durable retention,
purge API, shared cache, single-flight or distributed cache behavior.

Each dispatched embedding RPC counts as one `Usage.llm_calls`; cached document
vectors cost no call, and the query still requires one. This does not count text
items as separate calls. `tool_calls=0` and `output_tokens=0` are known facts.
Ollama's valid nonnegative integer `prompt_eval_count` supplies input/total tokens;
missing/invalid measurements remain unknown. Cost is unknown, not zero for "local".
Successful and failed searches aggregate dispatched attempts, retaining valid
measurements even for rejected vectors. Invalid accounting is not trusted.
No calls means measured zero usage. Cancellation propagates without results or
partial cache publication; durable cancellation accounting remains future work.

Call/batch/time bounds do **not** enforce task-wide token/USD reservations. No
embedding call retries automatically, even when a typed failure hints retryability.
HTTP 400/404/413/422 map to InvalidInputError, 401/403 to ForbiddenError, 408/timeouts
to OperationTimeoutError, transient connection/429/5xx to ProviderUnavailableError.
Malformed responses map to VerificationFailedError. Unexpected injected failures
become safe InternalError. Errors contain fixed public messages, not model bodies,
query text or document contents; usage stays internal accounting metadata.

## Verification and remaining gates

See [P2-03 test evidence](test-plan.md#p2-03--embeddings-và-hybrid-retrieval-offline).
Fake and Ollama HTTP translation share contract tests. Unit/integration cases cover
ranking/math, malformed vectors/accounting, privacy-before-embedding, routes, exact
dates, cached revocation, mutations during awaits, bounds, timeout and cancellation.

Live Ollama remains deferred by user choice. No real embedding model/dimensions,
Recall@5, semantic conflict detection, latency/cost benchmark, persistent vector DB,
learned reranker or API/worker/production context-to-LLM integration has been
accepted by these tests; P2-04 adds a separate fake-only composition.

P2-05 now supplies [synthetic retrieval oracles and evaluation](retrieval-evaluation.md)
for this composition. Its scripted-vector scores are fixture smoke only and do not
close real embedding/Recall@5 acceptance gates.

P2-07 validates falsey fake usage instead of replacing it with a default and uses the
validated model for script dimension checks. Cross-module MockTransport regressions
also cover second-call failure/cancellation and stale bindings after regrant. See
[offline acceptance](phase-two-acceptance.md); live model gates remain open.
