# Retrieval and citations — P2-02

P2-02 extends the P2-01 in-memory corpus with a deterministic lexical baseline,
tenant/ACL/effective-date filtering, structured citations and access revocation.
It implements the source Retriever search port without a database, embedding model,
hybrid index, reranker, API or LLM/context integration. P2 task IDs are local to this
repository; the source design specifies Phase 2 without assigning these IDs.
[P2-03 embeddings and hybrid retrieval](hybrid-retrieval.md) now builds on this
read policy; this page describes the synchronous lexical API.

Run the synthetic demonstration:

```powershell
uv run python -m apps.retrieval_smoke
```

It publishes v1/v2 with nonoverlapping effective periods, searches at the transition,
resolves a v2 citation, revokes its grants and demonstrates that old citations and
new searches are denied. JSON output includes citation identity and counts, not
document text. No network, files, settings, server, keys or model are required.

## Ports, requests and lexical baseline

`aegis.core.rag` adds RetrievalQuery, Citation, CitationRequest, EvidenceChunk,
ReadGrants and the Retriever protocol. InMemoryDocumentStore implements search
and resolve; `aegis.rag.retrieval` contains pure ranking/evidence helpers operating
only on already permitted documents. Those helpers do not access a corpus or act
as an authorization endpoint. Existing ingestion and its IDs/checksums are unchanged.

```python
hits = store.search("review window", current_principal, as_of, k=5)
if hits:
    # Resolve again at the point of use with a current trusted principal/read point.
    checked = store.resolve(hits[0].citation, current_principal, as_of)
    text = checked.chunk.text  # Untrusted data; not a system instruction.
```

`as_of` is required and must be a timezone-aware datetime; requests normalize it
to UTC. There is no implicit clock/"latest" fallback. Query text is nonblank, at
most 4,096 characters, and k is a strict integer from 1 to 50. Missing/wrong input
and a query with no word/number terms raise safe InvalidInputError.

For scoring only, tokenize NFC-normalized casefolded Unicode letters/numbers;
underscores and punctuation delimit words. Score is the count of distinct query
terms present in a chunk. Repetition cannot inflate it. Only positive matches are
returned. Ties sort by document ID, version, chunk index and chunk ID, independent
of publication order. Corpus-wide statistics do not include hidden documents.
Returned text/checksums are unchanged. This is not BM25, semantic similarity,
hybrid retrieval, reranking or a measured relevance/Recall@5 result.

## Read policy before content access

Every search and resolve revalidates its supplied Principal. The caller must provide
a **current, already authenticated** principal; this module does not validate a
session/token or compare policy versions with an external identity authority.
Read access requires all of:

1. `rag:read` in the principal's current scopes.
2. Exact resource/principal tenant equality.
3. At least one current role grant or explicit user-ID grant. Empty grants deny.
4. An effective interval containing `as_of`: start inclusive, end exclusive.
5. A single unambiguous active version for that document at that read point.

Admin has no implicit read bypass, and an explicit user grant still requires read
scope and tenant match. Current grant checks are not backdated: querying a historical
`as_of` does not bypass a subsequently revoked ACL.

The store keeps immutable version metadata headers separate from serialized text.
It filters tenant and active intervals, excludes ambiguous document timelines, and
checks current grants **before decoding any permitted text for ranking**. Denied,
foreign, inactive and conflicting versions never enter the scoring input or returned
candidate tuple. No raw queries, document text or denial details are logged.

When multiple versions of one tenant/document are active, the whole document is
excluded; citations to it are denied. This includes overlap with a hidden version,
so there is no fallback to an older visible version. Search returns no reason or
hidden-version count. Metadata should declare nonoverlapping intervals when a
version is published. There is no implicit interval rewrite or version-label ordering.
This detects ambiguous timelines, not semantic contradictions between different docs.

## Citations and point-of-use checks

A Citation binds tenant, document ID/version, prepared-document fingerprint, chunk
ID and chunk checksum. It contains no caller-provided URL to fetch. An EvidenceChunk
contains this citation, the exact chunk/offsets, permitted title/source reference,
effective interval and optional score. Search supplies a lexical score; resolution
has `score=None` because no query was scored. Chunk text/title/source references are
omitted from repr, but explicit serialization contains authorized data.

`resolve(citation, principal, as_of)` performs the same current tenant/scope/grant/
date/ambiguity checks again, then verifies fingerprint, exact chunk ID, checksum
and decoded document integrity. It does not trust a previously returned hit or a
caller-modified text object. A citation is a content reference, not a signed access
token: knowing every identity field still grants no permission.

Unknown, denied, inactive, ambiguous or foreign **document versions** produce the
same safe ForbiddenError, without revealing document existence/title. Invalid
citation shape is InvalidInputError. After access to a version is established,
fingerprint/chunk/checksum mismatch produces VerificationFailedError, with no chunk
returned. No result is substituted from a different version after a failed resolve.

Search returns an empty tuple for no permitted positive matches, including exhausted
or ambiguous source timelines. The caller must abstain or return partial as its
workflow requires; P2-02 does not generate an answer or declare task success.

## Mutable ACLs, immutable content

`update_read_access(document_id, version, grants, principal)` requires same-tenant
Admin plus `rag:manage_acl`. Its tenant comes only from the trusted principal.
The method validates the identity and replaces current ReadGrants; it does not
rewrite version metadata, chunk IDs or fingerprints. Unknown/unmanageable resources
use ForbiddenError. Duplicate ingest does not reset overridden/revoked grants.

The in-memory lock spans eligibility, body decoding and ranking/resolution. ACL
changes and publication linearize before or after one read, not midway through
its candidate selection. Tests coordinate an in-flight search and revocation to
verify this ordering, then require the next resolve to deny the old reference.
This is process-local ordering, not a distributed transaction or guarantee that
already returned bytes can be recalled. A consumer must resolve citations again
when assembling/publishing context. That LLM boundary is not wired yet.

Global user/session/role revocation remains the authentication/policy layer's
responsibility. Passing a stale principal cannot be detected by this prototype
without such an authority. P2-02 rechecks current local ACLs and whatever fresh
principal the trusted application supplies; it does not implement the whole M06
security engine or grant general administrative access.

## Evidence and remaining work

RAG-03 tests assert zero denied-body decoding and no private/foreign high-score
influence on visible candidates. RAG-04 tests cover start/end microsecond boundaries,
actual v1/v2 body selection and citation resolve at the same cutoff. RAG-05 partial
tests cover no match, forged citations and overlapping-version exclusion; no semantic
grounding/conflict verifier is claimed. RAG-06 partial tests cover local grant
revocation, fresh principal scopes, duplicate-ingest retention and concurrent ordering.

Unit tests cover query bounds, Unicode scoring, deterministic ties, citation/content
integrity, read-point validation and DTO round trips. Integration tests use only the
in-memory corpus and synthetic principals/text; they are not database/auth-provider,
live-model, financial-quality, security-certification or retrieval benchmarks.

P2-03 implements [embeddings/hybrid retrieval](hybrid-retrieval.md) separately.
P2-04 adds [local reranking and bounded context](context.md) with point-of-use checks.
P2-05 adds [synthetic dev evaluation](retrieval-evaluation.md).
Next steps remain representative/held-out evaluation, learned reranking if needed,
production context assembly/publication and semantic abstention/grounding verification,
durable storage and API/worker integration. Live Ollama acceptance is still deferred.

P2-06 adds [quote-only answer verification/publication](answers.md) using these
citations. Matching exact excerpts is distinct from verifying semantic claims.

P2-07 also compares decoded fingerprint/chunk count against stored version headers,
raising VerificationFailedError for a mismatch before exposing content. Header-based
candidate caps still apply before decoding. The [offline review](phase-two-acceptance.md)
retains current authorization/date semantics and does not introduce durable storage.
