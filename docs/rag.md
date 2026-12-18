# RAG ingestion foundation — P2-01

The source design specifies Phase 2 (ingestion, hybrid retrieval, citations and
permission filtering), but does not assign Phase 2 task IDs. **P2-01** is a local
repository work item: versioned text ingestion and deterministic chunking, tested
offline. It does not complete the Advanced RAG module or the whole RAG-01 gate.
P2-02 now adds [authorized lexical retrieval and citation resolution](retrieval.md)
to this same in-memory store; the sections below describe the ingestion boundary.

## Run the synthetic example

```powershell
uv run python -m apps.rag_smoke
```

The command constructs a trusted synthetic Admin principal, document metadata and
inline Markdown bytes, then ingests the same version twice. JSON output reports
one stored version, `created=true` for the first receipt and `created=false` for
the duplicate, with identical chunk IDs. It needs no settings, files, network,
database, model server or API key. It does not print document content.

## Contracts and boundaries

`aegis.core.rag` contains DocumentMetadata, IngestionConfig, DocumentChunk,
PreparedDocument, IngestReceipt and the DocumentPublisher port. The pure
`prepare_document` transformation and DocumentIngestor orchestration live in
`aegis.rag.ingestion`; InMemoryDocumentStore is a local in-memory publication
adapter. The application demonstration owns composition. Core/RAG import no
FastAPI, apps, database, HTTP or model implementations; import guard tests cover RAG.

Metadata requires tenant/document/version, title, source reference, media type and
a timezone-aware effective start. An optional effective end must be strictly later;
the stored interval describes `[effective_from, effective_until)`. UTC normalization
rejects values that overflow the representable UTC range. Read-role and read-user
grants are explicit sets with empty defaults. Equivalent timezone representations
and grant ordering canonicalize to the same metadata/fingerprint.

These are immutable declared access/time metadata. P2-02's reader enforces tenant,
current local grants and effective date before decoding/ranking content, and rejects
ambiguous active timelines. It keeps mutable current grants separate from version
metadata. Admin has no global read bypass; this is not an external authentication
or live identity/policy authority.

## Ingestion authorization and parsing

DocumentIngestor requires an already authenticated/trusted Principal with matching
tenant, Admin role and `rag:ingest` scope. Denial happens before preparation or
publisher invocation. It does not authenticate callers or create an API route.
The pure preparation helper only transforms caller-owned bytes and performs no
corpus reads/writes; it is not an authorization endpoint.

Supported media types are `text/plain` and `text/markdown`. Parsing means strict
UTF-8 decoding with one optional leading BOM removed. Markdown is retained as raw
text, without AST parsing, HTML rendering, script execution or instruction promotion.
Whitespace/newlines/Unicode are otherwise preserved, with no Unicode normalization.
Empty/whitespace-only documents, invalid UTF-8, binary-like control characters,
wrong payload types and oversized sources fail with safe InvalidInputError.
`source_ref` is metadata only: neither URLs nor local file paths are fetched.

Default limits are 256,000 source bytes, 512 characters per chunk, 64 overlapping
characters and at most 1,024 emitted chunks. Limits are validated; overlap must be
smaller than the window. Preparation completes before any publish call, so a parse
or chunk-limit failure never publishes a completed prefix.

## Checksums, windows and version identity

The source checksum covers exact input bytes, including a BOM when present. The
text checksum covers UTF-8 re-encoding of decoded text. The version fingerprint
covers canonical metadata, full configuration, pipeline version and both checksums.
Chunk IDs cover that fingerprint, character interval and chunk-text checksum.
Hashes use SHA-256 over sorted-key compact UTF-8 JSON/bytes. They identify content
and processing configuration; they are not signatures or authorization grants.

Character windows advance by `chunk_size_chars - overlap_chars`; offsets are
zero-based half-open Python Unicode code-point indices. Windows preserve their
exact text slices. Whitespace-only windows are omitted; emitted indices remain
contiguous. Stop when a window reaches the end, rather than emitting an overlap-only
tail. These are character bounds, not tokenizer, semantic or grapheme boundaries.
Quality/tokenization-aware splitting remains future work.

Publication validates an entire PreparedDocument. Since this parser only removes
an optional UTF-8 BOM, it can reconstruct either possible source, verify its byte
checksum and rerun preparation. This checks bounds, pipeline version, text/hash,
metadata, intervals, chunks and IDs together before store mutation. Returned
publisher receipts are also validated against the prepared identity and chunk IDs;
malformed/mismatched receipts raise VerificationFailedError.

The in-memory adapter snapshots canonical JSON under `(tenant, document, version)`.
Under a lock, identical publication returns a duplicate receipt; different bytes,
metadata, grants or configuration at the same key are rejected without overwrite.
A new version or tenant has a different fingerprint and chunk identity. Existing
versions stay unchanged. P2-02 adds a scoped reader and mutable ACL overlay; access
revocation does not change immutable content hashes or get reset by duplicate ingest.

The DocumentPublisher contract requires complete atomic publication. The local
adapter uses a single dictionary assignment after full validation and a lock for
concurrent publication. This is process-local evidence, not a database transaction,
durability, distributed concurrency or crash-recovery guarantee. External adapters
will need their own transaction/atomicity tests. Unexpected publisher failures become
safe InternalError; the orchestrator cannot roll back arbitrary external effects.

## Fixtures and evidence

[Synthetic policy v1](../fixtures/rag/policy_v1.md),
[v2](../fixtures/rag/policy_v2.md) and the reviewed
[v1 chunk bundle](../fixtures/rag/policy_v1.chunks.json) are committed test fixtures.
Their fictional content is not financial guidance or a retrieval benchmark. Tests
compare the golden without rewriting it. `.gitattributes` fixes Markdown fixture
line endings to LF so raw-byte checksums agree on Windows and Linux. There is no
silent migration of an existing document version after a fixture/config change.

RAG-01 partial evidence includes idempotent ingest, new-version isolation, no prefix
publication, deterministic chunks/checksums and concurrent duplicate publication.
Other tests cover UTF-8/BOM/Unicode/newlines, offsets, bounds, metadata validation,
forged bundles, receipt validation and zero parser/publisher calls on denied ingest.
Representations omit text, titles, source references and reader user IDs. Explicit
document serialization still contains content and grants and is not a logging API.

Not implemented: PDF/DOCX/OCR parsing, file/URL loaders, durable vector/database
storage, learned reranking, external identity/policy authority,
semantic abstention/grounding verification, RAG-to-harness
wiring, API/worker integration or retrieval/financial benchmarks. Live Ollama
acceptance remains deferred by the user's earlier choice.

P2-02 implements permission/effective-date-aware lexical retrieval and citations;
P2-03 adds [embeddings/hybrid retrieval](hybrid-retrieval.md). P2-04 adds
[local reranking/bounded context](context.md). P2-05 adds [synthetic evaluation fixtures/runner](retrieval-evaluation.md). Real/held-out
quality acceptance, learned-reranker acceptance and production context integration remain next. No source
task IDs beyond Phase 1 are implied by this local breakdown.

P2-07 regression review makes None the only absent-config fallback. Invalid falsey
Python values such as False/0/empty string/list fail the config contract before
parsing/publication. Valid input and fixture fingerprints are unchanged. See the
[review findings and acceptance boundary](phase-two-acceptance.md).
