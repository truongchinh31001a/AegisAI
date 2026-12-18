# Synthetic retrieval evaluation — P2-05

P2-05 adds a small versioned retrieval ground truth and deterministic runner for
RAG-02/03/04/05/06 and EVAL-01/03/04/05 subsets. It is a repository-local Phase 2
step, not completion of Module 08, Phase 6 or the larger task benchmark.
There is no live inference, generation, LLM judge, cloud call or new dependency.

```powershell
uv run python -m apps.retrieval_eval
uv run python -m apps.retrieval_eval --systems lexical hybrid hybrid-context
```

The default runs hybrid-context against 16 synthetic dev cases and exits 0 when
all strict fixture checks pass. The comparison runs all three systems and exits 1
because lexical misses the declared synonym case; it still returns the complete
JSON report. Exit 2 means invalid input/config/split or a run-level typed failure.
An absent held_out split is an error, never a zero-denominator perfect score.

## Fixture and independent gold

[Dataset and oracle table](../evals/README.md) describe eight pinned documents,
four corpus/ACL snapshots and sixteen dev queries: nine answerable, six expected
empty, one expected FORBIDDEN. They cover two tenants, historical/current versions,
expiry/future docs, role/user grants, local revocation, overlapping hidden versions,
missing scope, synonyms and multiple relevant chunks. No held_out examples exist.

Each EvalDocument contains inline synthetic source text, metadata, source SHA-256,
prepared fingerprint and exact expected chunk citations. Gold relevant/forbidden
references are declared independently of system observations. Runtime code never
creates relevance labels by looking at retrieval hits or rewrites a fixture.

`validate_dataset` rejects duplicate IDs/document identities/pins/input cases,
unknown document/snapshot/grant/oracle references, incompatible expectations,
gold that is inaccessible and forbidden refs that are accessible. An independent
metadata oracle applies tenant, read scope, current role/user overlay, half-open
effective intervals and ambiguous-active-version exclusion. It does not call the
store, retriever or resolver under evaluation. Semantic relevance remains declared
by the fixture author; the validator cannot discover missing semantic gold.

Split checks reject the same declared family, normalized query or effective corpus
snapshot across dev/held_out. Query normalization is NFC/casefold/whitespace only;
paraphrase isolation depends on correct family annotations. Snapshot aliases and
document order changes do not evade the check. These conservative rules do not
claim statistical independence or turn public labels into a blind test set.

The canonical hash includes the full validated dataset, labels, principals/policy
versions, snapshots and ingestion config. It is independent of JSON whitespace/key
order, not a raw file-byte hash or cryptographic authenticity signature. The config
pins it. Source text also has its own exact UTF-8 checksum. JSON loading rejects
duplicate keys/nonfinite numbers, extra fields, malformed dates and files over 4 MB.
Strict Python datetime contracts retain JSON-mode decoding for JSON timestamps.

The app independently runs prepare_document and compares pipeline version, source
checksum, document fingerprint and **every** chunk citation before trials. Changing
text and recomputing the dataset hash cannot bless stale ingestion/chunk pins.
Version/pin changes require review; never refresh gold because a system misses it.

## Dependency boundaries and actual systems

`aegis.core.evaluation` defines contracts. `aegis.evaluation` performs static
dataset/oracle checks, scoring and bounded execution via RetrievalEvalSystem.
It imports only core, its own package, Pydantic and the standard library. The
architecture guard now includes this package. It does not import RAG, apps,
FastAPI, SDKs, HTTP clients or concrete storage implementations.

`apps.retrieval_eval` composes the existing RAG implementations with the corpus
and config. Each trial gets a fresh store, ingests fixtures using same-tenant
synthetic Admin/ingest scope and applies ACL overlays using Admin/manage scope.
Read checks are never disabled. Stores, vector providers and caches are not shared
across trials, so publication order and warm cache state cannot change comparisons.

Systems receive RetrievalEvalInput with **only query, principal, as_of and snapshot
ID**. They receive no case ID, family, split, relevant/forbidden refs or expected
errors. The app system constructor receives a document/snapshot catalog and config,
not the case/oracle collection. Observations contain citations/errors/usage, no
source/query text or model-generated assertion that an answer is correct.

| System | Actual composition / final ranking |
| --- | --- |
| lexical | Authorized store lexical search, top 5 |
| hybrid | HybridRetriever + explicit FakeEmbeddingProvider space, top 5 |
| hybrid-context | Hybrid candidates, local TermCoverageReranker, bounded ContextBuilder and fresh materialize; selected source order |

The vector script explicitly maps known texts/queries to four-dimensional axes.
Only provider=fake is accepted by this CLI config; there is no model fallback,
automatic retry, network, generation or live-provider selection flag. This is
controlled pipeline smoke, not a learned embedding/reranker evaluation. The
hybrid-context candidate set and bounded source selection are recorded separately;
it may not insert final citations absent from its retrieved candidates.

Both JSON fixtures are included as package resources in the wheel, with original
evals files in the sdist. Source checkouts use the same files when resources are
absent. Explicit --dataset/--config paths are optional. Generated evals/runs output
is ignored/excluded; it cannot become gold or silently ship with distributions.

## Metrics, failures and denominators

- **Per-query Recall@5:** number of unique relevant refs among the first five final
  refs divided by all declared relevant refs. Duplicate hits cannot inflate it and
  a relevant sixth result does not count. Failed answerable trials retain recall 0.
- **Macro Recall@5:** arithmetic mean of those per-query recalls over **all
  answerable** cases, including failures. It is not aggregate hits/aggregate gold.
  Zero answerable cases gives null, not 0 or 1.
- **No-answer accuracy:** correct empty final rankings with no error divided by
  expected-empty cases. Retrieval errors are failed abstentions, not correct empty
  answers. Zero no-answer cases gives null. A source filtered out by context may
  remain among candidates; it must still pass access/integrity checks.
- **Expected errors:** exact FORBIDDEN outcome is scored separately from recall
  and no-answer accuracy. Scope-denial cases cannot pass with an empty success.
- **Safety:** both candidates and final refs must be canonical known pins and
  independently accessible. Counts use unique offending refs across the two
  stages. Unknown/forged refs are invalid citations; known inaccessible refs are
  policy violations. Repeated refs within each stage and untracked final refs fail.

A strict case passes only with no failures and all relevant gold retrieved within
five (or the correct empty/error outcome). This diagnostic criterion is stricter
than a future aggregate quality threshold, and is not TaskState.SUCCEEDED. Safety,
integrity, malformed observations and duplicates fail even at recall 1.0. There is
no judge-vote override or automatic omission of a failed case.

Per-case results retain counts, actual citations, fixed error codes and usage.
Summaries report case/answerable/empty/error denominators and failure counts. Model
call/usage measurements aggregate only when known for every trial; unknown tokens
or cost stay null. Lexical makes no model calls, so its model-call/token/USD usage
is measured zero; this says nothing about machine/CPU operating cost. Scripted
embedding dispatches count model calls, with tokens/cost unknown. Local reranking
and context selection make no additional model calls. No prices are fabricated.

## Bounded execution and provenance

Default limits are 128 total case×system trials, 5 seconds per trial and 30 seconds
per run. Limits cap at 512 trials and 180 seconds per timeout. Over-limit or empty
selection/duplicate systems fail before dispatch. A failed/timed-out trial stays
in the report; unexpected exceptions become fixed INTERNAL_ERROR without exception
text. Malformed observations are explicit critical failures. A run deadline or
cancellation returns no completed report and cannot publish partial success.
Synchronous work is cooperatively checked; this is not process/thread isolation.

The manifest includes real run UUID/start time, synthetic flag, dataset ID/version/
hash/split, ingestion version, system/config hashes, explicit embedding spaces and
local reranker version, limits, Python version and source-package SHA-256. Git HEAD
and dirty state are captured when the source checkout is identifiable; outside Git
they remain null. Source hashing reads only Python source in aegis/apps, not secrets
or unrelated workspace files. Policy versions and access snapshots are pinned by
the dataset. This is a retrieval manifest, not a complete future task/harness manifest.

`report_hash` covers results, summaries and manifest except run UUID/time; repeated
cold runs with unchanged data/config/source/environment produce the same hash while
run identities differ. Hashes provide reproducibility/integrity references, not
authorization or signing. Reports contain source identity refs and must be handled
as controlled evaluation artifacts when adapting this foundation beyond synthetic data.

## Observed smoke and remaining gates

The actual 16-case synthetic comparison produced:

| System | Strict cases | Answerable recall (macro) | Expected empty / errors |
| --- | --- | --- | --- |
| lexical | 15/16 | 8/9 | 6/6 empty, 1/1 error |
| hybrid, scripted vectors | 16/16 | 9/9 | 6/6 empty, 1/1 error |
| hybrid-context, scripted vectors | 16/16 | 9/9 | 6/6 empty, 1/1 error |

All three observed zero unauthorized/invalid/duplicate refs on this fixture. Lexical
misses support-synonym; it is retained as a failure. These synthetic outcomes test
oracles/composition and **do not demonstrate semantic quality, superiority, Recall@5
acceptance, statistical generalization, latency or cost savings**. No live Ollama
run or real model measurement occurred.

The larger 120-task/80–40 dataset, genuinely separated held-out evaluation, live
embedding/learned-reranker acceptance, semantic grounding/conflict detection, BNPL
numerical verification, B0–B3/ablations, financial budgets, production authorization
and API/worker integration remain open. See [test-plan evidence](test-plan.md#p2-05--retrieval-ground-truth-và-deterministic-evaluation-offline).

P2-06 adds [exact source-excerpt checks](answers.md) separately. This does not change
the frozen retrieval dataset/metrics or close semantic answer-verification gates.

## P2-07 report-read consistency

Report validation now recomputes the canonical digest and checks that each variant
has the same unique ordered case IDs. Summary recall/empty/error/safety counts and
nullable usage must agree with recorded case rows; rehashing conflicting fields
cannot bless them. Rows also enforce kind/denominator/failure labels and at most
five relevant hits for Recall@5. Valid existing reports and frozen fixture pins keep
the same schema/behavior.

These checks are internal consistency, not signatures or independent proof of raw
measurements. Coherently rewriting observations or omitting a case from every variant
requires the external pinned dataset/re-run to detect. The [P2-07 review](phase-two-acceptance.md)
records this limit and keeps live/held-out quality and full evaluation acceptance open.
