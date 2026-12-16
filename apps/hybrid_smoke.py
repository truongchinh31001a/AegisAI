"""Explicit offline demonstration. Scripted vectors make no semantic-quality claim."""

import asyncio
import json
from datetime import UTC, datetime

from aegis.core.contracts import Principal, Role
from aegis.core.embeddings import EmbeddingModel
from aegis.core.hybrid import EmbeddingRoute, HybridConfig
from aegis.core.rag import DocumentMetadata, ReadGrants
from aegis.rag import DocumentIngestor, HybridRetriever, InMemoryDocumentStore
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
    DocumentIngestor(store).ingest(
        DocumentMetadata(
            tenant_id="synthetic",
            document_id="policy",
            version="v1",
            title="Synthetic repayment policy",
            source_ref="fixture:synthetic-policy",
            media_type="text/plain",
            effective_from=at,
            reader_roles=(Role.VIEWER,),
        ),
        b"Synthetic repayment guide.",
        admin,
    )
    model = EmbeddingModel(provider="fake", name="synthetic-embedding", revision="v1", dimensions=2)
    provider = FakeEmbeddingProvider(
        model, {"Synthetic repayment guide.": (1.0, 0.0), "debt": (1.0, 0.0)}
    )
    retriever = HybridRetriever(
        store,
        provider,
        HybridConfig(
            model=model, allowed_routes=(EmbeddingRoute(tenant_id="synthetic", model=model),)
        ),
    )
    first = await retriever.search("debt", reader, at)
    cached = await retriever.search("debt", reader, at)
    resolved = store.resolve(first.hits[0].evidence.citation, reader, at)
    store.update_read_access("policy", "v1", ReadGrants(), admin)
    revoked = await retriever.search("debt", reader, at)
    return {
        "mode": "synthetic-offline",
        "hits": len(first.hits),
        "lexical_score": first.hits[0].lexical_score,
        "dense_rank": first.hits[0].dense_rank,
        "model": model.model_dump(mode="json"),
        "citation": resolved.citation.model_dump(mode="json"),
        "usage": first.usage.model_dump(mode="json"),
        "cached_usage": cached.usage.model_dump(mode="json"),
        "cache_hits": cached.cache_hits,
        "after_revocation_hits": len(revoked.hits),
    }


def main() -> None:
    print(json.dumps(asyncio.run(run_smoke()), ensure_ascii=True))


if __name__ == "__main__":
    main()
