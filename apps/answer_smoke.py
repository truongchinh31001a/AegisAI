"""Fake-only exact source excerpts with post-generation and saved-result access checks."""

import asyncio
import json
from datetime import UTC, datetime

from aegis.core.answers import AnswerDraft
from aegis.core.contracts import Principal, Role
from aegis.core.errors import ForbiddenError
from aegis.core.json import canonical_json
from aegis.core.llm import ModelMessage, ModelRequest
from aegis.core.rag import DocumentMetadata, ReadGrants
from aegis.llm.fake import FakeCompletion, FakeLLMProvider
from aegis.rag import ContextBuilder, DocumentIngestor, InMemoryDocumentStore, TermCoverageReranker
from aegis.rag.answers import EXTRACTIVE_ANSWER_INSTRUCTION, ExtractiveAnswerVerifier


async def run_smoke() -> dict[str, object]:
    at = datetime(2026, 6, 1, tzinfo=UTC)
    admin = Principal(
        user_id="synthetic-admin",
        tenant_id="synthetic",
        roles=(Role.ADMIN,),
        scopes=("rag:ingest", "rag:manage_acl"),
        policy_version="synthetic-v1",
    )
    reader = Principal(
        user_id="synthetic-reader",
        tenant_id="synthetic",
        roles=(Role.VIEWER,),
        scopes=("rag:read",),
        policy_version="synthetic-v1",
    )
    store = InMemoryDocumentStore()
    for version, text, begin, end in (
        ("v1", "Synthetic review window: seven days.", datetime(2026, 1, 1, tzinfo=UTC), at),
        ("v2", "Synthetic review window: fourteen days.", at, None),
    ):
        DocumentIngestor(store).ingest(
            DocumentMetadata(
                tenant_id="synthetic",
                document_id="policy",
                version=version,
                title="Synthetic policy",
                source_ref="fixture:policy",
                media_type="text/plain",
                effective_from=begin,
                effective_until=end,
                reader_roles=(Role.VIEWER,),
            ),
            text.encode(),
            admin,
        )
    builder = ContextBuilder(store, TermCoverageReranker())
    refs = tuple(item.citation for item in store.search("review window", reader, at))
    bundle = await builder.build("review window", refs, reader, at)
    verifier = ExtractiveAnswerVerifier(builder)
    user_data = verifier.prepare(bundle, reader, at)
    chunk = bundle.items[0].evidence.chunk
    # Scripted output is not an observation of live model correctness.
    text = canonical_json(
        {
            "context_hash": bundle.content_hash,
            "status": "ANSWER",
            "quotes": [
                {
                    "source_label": "S1",
                    "start_char": chunk.start_char,
                    "end_char": chunk.end_char,
                    "text": chunk.text,
                }
            ],
        }
    )
    provider = FakeLLMProvider([FakeCompletion(text=text)])
    if user_data is None:
        raise AssertionError("Synthetic fixture requires one selected source")
    response = await provider.generate(
        ModelRequest(
            model="synthetic-generation",
            messages=(
                ModelMessage(role="developer", content=EXTRACTIVE_ANSWER_INSTRUCTION),
                user_data,
            ),
        )
    )
    draft = verifier.parse(response.messages[0].content)
    answer = verifier.verify(bundle, draft, reader, at)
    published = verifier.publish(answer, bundle, reader, at)
    store.update_read_access("policy", "v2", ReadGrants(), admin)
    blocked = False
    try:
        verifier.publish(answer, bundle, reader, at)
    except ForbiddenError:
        blocked = True
    empty = await builder.build("review window", (), reader, at)
    assert verifier.prepare(empty, reader, at) is None
    abstained = verifier.verify(
        empty, AnswerDraft(context_hash=empty.content_hash, status="ABSTAIN"), reader, at
    )
    return {
        "mode": "synthetic-offline",
        "state": published.state,
        "quotes": len(published.quotes),
        "source_version": published.quotes[0].citation.version,
        "verifier_version": published.verifier_version,
        "answer_hash": published.answer_hash,
        "generation_calls": len(provider.requests),
        "message_roles": [item.role for item in provider.requests[0].messages],
        "revoked_publication_blocked": blocked,
        "empty_state": abstained.state,
    }


def main() -> None:
    print(json.dumps(asyncio.run(run_smoke()), ensure_ascii=True))


if __name__ == "__main__":
    main()
