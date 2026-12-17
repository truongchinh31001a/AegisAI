# Exact source excerpts and publication checks — P2-06

P2-06 is a repository-local Phase 2 step for the remaining source/answer boundary.
It adds typed extractive drafts, strict parsing, deterministic excerpt validation
and fresh authorization before result release. It supports **verbatim source
excerpts only**; it does not verify free-form claims, semantic relevance, source
truth, arithmetic or contradictions between different documents.

```powershell
uv run python -m apps.answer_smoke
```

The fake-only CLI ingests two policy versions, selects v2 at its exact effective
boundary, builds context and makes one scripted generation call. It checks and
releases an excerpt, revokes its grant, then demonstrates denial of the saved result.
An empty context abstains without another generation call. Output contains counts,
state/source version and hashes, not quote/answer text. No model server, network,
database, key or settings are required. This is not a live-model quality result.

## Contracts and module boundaries

`aegis.core.answers` defines ContextMaterializer, AnswerLimits, QuoteDraft,
AnswerDraft, CitedExcerpt and ExtractiveAnswer. `aegis.rag.answers` implements
ExtractiveAnswerVerifier. It uses only core types, Pydantic and the standard library;
there is no app, web framework, HTTP client, provider SDK or LLM implementation
dependency. ContextBuilder satisfies the injected ContextMaterializer port.

There is no new generic generation service, API/worker/harness route or model
selection policy. The explicit app smoke composes the existing FakeLLMProvider.
A future real generation composition must still authorize its provider/model route,
enforce its own request/task budgets and account for successful/failed calls.
The default Ollama generation/embedding settings remain unchanged; live testing
stays deferred by user choice.

## Draft format and untrusted output

AnswerDraft has context_hash, status (ANSWER or ABSTAIN) and quotes. Each QuoteDraft
contains only source_label, absolute document start_char/end_char and text. ANSWER
requires at least one quote; ABSTAIN requires none. There are no free prose,
paraphrase, tool, claim, explanation or caller-provided citation fields.

`parse` reads a bounded JSON string with duplicate-key/nonfinite rejection, rejects
extra fields and validates the full draft. Code fences and malformed output are
not stripped/repaired, and failure does not trigger another model call. Unknown
labels, unsupported offsets and output over hard schema bounds fail verification.
Direct typed-object misuse uses the existing safe InvalidInputError boundary.

`prepare` materializes fresh canonical context and returns one **user** message:
canonical JSON with context_hash and the existing question/source data. The context
pin binds the exact question, read point and selected source payload. It is not a
secret or an access token. EXTRACTIVE_ANSWER_INSTRUCTION is a separate fixed,
code-owned instruction including the local JSON schema. Runtime source text,
metadata and the hash enter only user data, never trusted instructions.

```python
from aegis.rag import ExtractiveAnswerVerifier
from aegis.core.llm import ModelMessage, ModelRequest
from aegis.rag.answers import EXTRACTIVE_ANSWER_INSTRUCTION

verifier = ExtractiveAnswerVerifier(context_builder)
data = verifier.prepare(bundle, current_principal, as_of)
if data is not None:
    # The application owns authorized routing, call bounds and generation usage.
    response = await explicitly_authorized_provider.generate(
        ModelRequest(
            model=explicit_model,
            messages=(
                ModelMessage(role="developer", content=EXTRACTIVE_ANSWER_INSTRUCTION),
                data,
            ),
        )
    )
    # A caller must validate its provider response envelope before selecting text.
    draft = verifier.parse(response.messages[0].content)
    answer = verifier.verify(bundle, draft, current_principal, as_of)
    result = verifier.publish(answer, bundle, current_principal, as_of)
```

This example is an explicit composition, not a production endpoint. There must be
no generation dispatch when prepare returns None. The existing raw provider remains
responsible for response/model validation and its deadline; this local verifier
does not add retries, repair loops, routing or a separate usage ledger.

## Deterministic excerpt checks

For every answer, verify re-authorizes/materializes the original bundle before
checking the draft and once again before returning:

1. Draft context_hash must match the selected canonical context.
2. Each source_label must name a retained context item (S1–S50, subject to actual selection).
3. Offsets must lie entirely inside that chunk and match the proposed text length.
   Offsets count Python Unicode characters in the **original document**, not bytes,
   tokens or a chunk-relative offset.
4. The proposed text must exactly equal the canonical source slice. No trimming,
   casefolding, Unicode normalization, paraphrasing or implicit correction occurs.
5. Duplicate/overlapping absolute spans in one document version are rejected,
   including when overlapping ingestion chunks have different source labels.
   Disjoint excerpts and excerpts from different documents remain possible.
6. The returned CitedExcerpt is rebuilt from that slice and canonical citation;
   it has its own quote checksum in addition to the original chunk checksum.

The model cannot replace tenant/document/version/fingerprint/chunk/checksum. A
matching quote is evidence of source fidelity only. It can still be irrelevant,
incomplete, false in the source or contradictory to another valid excerpt. Even a
one-character exact excerpt is not treated as proof of a factual/financial claim.
No lexical heuristic or LLM judge is presented as a semantic verifier.

## Results, abstention and saved-result release

ExtractiveAnswer uses the fixed verifier version exact-source-excerpts-v1 and states:

- **EXTRACTED / SOURCE_EXCERPTS:** quotes match a fully selected context.
- **PARTIAL / CONTEXT_PARTIAL:** valid excerpts retain the context's selection
  omissions (source/character limit or score threshold). Caveats cannot be upgraded
  away by editing the result and recomputing a hash.
- **ABSTAIN:** no quotes. NO_SOURCES means no *selected* sources, preserving context
  reasons such as CHAR_LIMIT; DRAFT_ABSTAINED means the producer abstained despite
  selected sources. Neither reason claims automatic semantic absence/conflict detection.

These are extraction outcomes, not TaskState.SUCCEEDED, verified reasoning or a
complete financial answer. An ANSWER draft against empty context fails rather than
creating an unsupported result. Invalid/denied citations are errors, not an empty
success or silent removal of a problematic quote.

Results retain tenant/principal fingerprint, as_of, corpus/ACL revision, context hash,
selection caveats, exact citations/spans/checksums and an answer_hash over their
canonical payload. Quote text is omitted from repr; explicit JSON contains authorized
data and is not public telemetry. The hash is not a signature or access capability.

`publish` is the point-of-use check for a saved result. It revalidates the result,
reconstructs its draft, re-runs current canonical verification and requires exact
equality with the saved record. Changing a citation/version, text, reason or context
binding and recomputing the hash cannot bypass canonical reads. Call this before
each later release; do not treat a prior verified DTO as durable permission.

Context materialization rechecks current read scope/tenant/grants/principal/date and
tenant-local revision. Revocation while generation is pending or during local
verification blocks release. Historical as_of is an explicit fixed read point and
cannot restore current revoked ACLs; a different read point requires rebuilt context.
The caller must supply fresh authenticated identity. Local checks do not implement
an external identity authority, distributed transactions or recall of bytes already
handed off. A change after the final local check is ordered after that read.

## Limits and errors

| Control | Default | Hard range / behavior |
| --- | --- | --- |
| Prepared user-message characters | 32,768 | 1–131,072; includes hash wrapper and serialized context |
| Raw model JSON characters | 32,768 | 1–131,072 before parsing |
| Quotes | 8 | 1–32 configured cap, 32 hard schema cap |
| Total quoted characters | 8,192 | 1–65,536; each quote at most 8,192 |
| Absolute source offsets | — | Strict integers 0–1,000,000; must also fit actual canonical chunk |

Limits never truncate sources. The prepared wrapper has its own size budget in
addition to ContextConfig's original message budget. These are character/output
bounds, not token estimates, model context-window guarantees or USD reservations.
Local computation is bounded by these inputs; there is no new asynchronous operation
or hard CPU preemption in the verifier.

Malformed/model output, mismatching hash/span/text, unknown labels, overlap and
tampered saved results produce safe VerificationFailedError. Configured size/count
caps produce BudgetExceededError. Invalid typed inputs use InvalidInputError;
stale/denied access uses ForbiddenError; unexpected injected failures become fixed
InternalError. No partial excerpts, source text or exception details enter errors.
Generation usage remains with the caller's existing provider accounting, including
a failed quote-validation/publication attempt; no false zero-cost model result is added.

## Evidence and remaining gates

See [P2-06 test evidence](test-plan.md#p2-06--exact-source-excerpts-và-publication-checks-offline).
Tests cover exact/Unicode/nonzero offsets, context pins, fabricated/split/overlapping
quotes, schema/prose/citation injection, exact configured boundaries, partial/empty
outcomes, changed current identity/date/grants, rehashed saved citations, revocation
after a fake response and between validation checks, safe failures and the offline CLI.

Remaining: free-form semantic relevance/grounding/conflict and numerical verification,
learned/live-model acceptance, larger/held-out evaluation, real generation routing/
task budgets, durable auth/storage, API/worker/harness integration and final Phase 2
acceptance review. Exact excerpt checks do not close those gates.
