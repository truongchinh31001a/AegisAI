"""Explicit fake-only hybrid → local reranking → bounded context → fake generation."""

import asyncio
import json
from datetime import UTC, datetime

from aegis.core.context import ContextConfig
from aegis.core.contracts import Principal, Role
from aegis.core.embeddings import EmbeddingModel
from aegis.core.errors import ForbiddenError
from aegis.core.hybrid import EmbeddingRoute, HybridConfig
from aegis.core.llm import ModelMessage, ModelRequest
from aegis.core.rag import DocumentMetadata, ReadGrants
from aegis.llm.fake import FakeCompletion, FakeLLMProvider
from aegis.rag import (
    ContextBuilder,
    DocumentIngestor,
    HybridRetriever,
    InMemoryDocumentStore,
    TermCoverageReranker,
)
from aegis.rag.context import CONTEXT_INSTRUCTION
from aegis.rag.embeddings import FakeEmbeddingProvider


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
    texts = {
        "policy": "Synthetic review window: fourteen days.",
        "guide": "Synthetic review guide.",
    }
    for identity, text in texts.items():
        DocumentIngestor(store).ingest(
            DocumentMetadata(
                tenant_id="synthetic",
                document_id=identity,
                version="v1",
                title="Synthetic policy",
                source_ref=f"fixture:{identity}",
                media_type="text/plain",
                effective_from=at,
                reader_roles=(Role.VIEWER,),
            ),
            text.encode(),
            admin,
        )
    model = EmbeddingModel(provider="fake", name="synthetic-embedding", revision="v1", dimensions=2)
    vectors = {texts["policy"]: (1.0, 0.0), texts["guide"]: (0.9, 0.1), "review window": (1.0, 0.0)}
    retrieval = await HybridRetriever(
        store,
        FakeEmbeddingProvider(model, vectors),
        HybridConfig(
            model=model, allowed_routes=(EmbeddingRoute(tenant_id="synthetic", model=model),)
        ),
    ).search("review window", reader, at)
    builder = ContextBuilder(store, TermCoverageReranker(), ContextConfig(max_sources=1))
    bundle = await builder.build(
        "review window", tuple(hit.evidence.citation for hit in retrieval.hits), reader, at
    )
    provider = FakeLLMProvider(
        [FakeCompletion(text="Synthetic review window: fourteen days [S1].")]
    )
    message = builder.materialize(bundle, reader, at)
    if message is not None:
        await provider.generate(
            ModelRequest(
                model="synthetic-generation",
                messages=(ModelMessage(role="developer", content=CONTEXT_INSTRUCTION), message),
            )
        )
    selected = bundle.items[0].evidence.citation
    store.update_read_access(selected.document_id, selected.version, ReadGrants(), admin)
    revoked = False
    try:
        builder.materialize(bundle, reader, at)
    except ForbiddenError:
        revoked = True
    return {
        "mode": "synthetic-offline",
        "state": bundle.state,
        "reasons": bundle.reasons,
        "sources": len(bundle.items),
        "reranker": bundle.reranker,
        "context_chars": bundle.context_chars,
        "content_hash": bundle.content_hash,
        "retrieval_usage": retrieval.usage.model_dump(mode="json"),
        "generation_calls": len(provider.requests),
        "message_roles": [message.role for message in provider.requests[0].messages]
        if provider.requests
        else [],
        "revoked_context_blocked": revoked,
    }


def main() -> None:
    print(json.dumps(asyncio.run(run_smoke()), ensure_ascii=True))


if __name__ == "__main__":
    main()
