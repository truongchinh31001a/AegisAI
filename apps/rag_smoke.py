"""Explicit synthetic ingestion demo; no server, filesystem input or network."""

import json
from datetime import UTC, datetime

from aegis.core.contracts import Principal, Role
from aegis.core.rag import DocumentMetadata, IngestionConfig
from aegis.rag import DocumentIngestor, InMemoryDocumentStore


def run_smoke() -> dict[str, object]:
    principal = Principal(
        user_id="synthetic-admin",
        tenant_id="synthetic-tenant",
        roles=(Role.ADMIN,),
        scopes=("rag:ingest",),
        policy_version="synthetic-v1",
    )
    metadata = DocumentMetadata(
        tenant_id="synthetic-tenant",
        document_id="synthetic-policy",
        version="v1",
        title="Synthetic report policy",
        source_ref="fixture:synthetic-policy",
        media_type="text/markdown",
        effective_from=datetime(2026, 1, 1, tzinfo=UTC),
        reader_roles=(Role.VIEWER,),
    )
    source = (
        b"# Synthetic policy\n\nReports cite their supplied snapshot and evidence.\n"
        b"This is fictional test data.\n"
    )
    store = InMemoryDocumentStore()
    ingestor = DocumentIngestor(store, IngestionConfig(chunk_size_chars=64, overlap_chars=16))
    first = ingestor.ingest(metadata, source, principal)
    duplicate = ingestor.ingest(metadata, source, principal)
    return {
        "first": first.model_dump(mode="json"),
        "duplicate": duplicate.model_dump(mode="json"),
        "document_count": store.document_count,
    }


def main() -> None:
    print(json.dumps(run_smoke(), ensure_ascii=True))


if __name__ == "__main__":
    main()
