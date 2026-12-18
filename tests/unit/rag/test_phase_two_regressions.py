from dataclasses import replace
from datetime import UTC, datetime
from typing import cast

import pytest

from aegis.core.contracts import Principal, Role, Usage
from aegis.core.embeddings import EmbeddingModel, EmbeddingRequest
from aegis.core.errors import InvalidInputError, VerificationFailedError
from aegis.core.rag import DocumentMetadata, IngestionConfig
from aegis.rag import DocumentIngestor, InMemoryDocumentStore, prepare_document
from aegis.rag.embeddings import FakeEmbeddingProvider

AT = datetime(2026, 6, 1, tzinfo=UTC)


def metadata() -> DocumentMetadata:
    return DocumentMetadata(
        tenant_id="a",
        document_id="policy",
        version="v1",
        title="Synthetic",
        source_ref="fixture:policy",
        media_type="text/plain",
        effective_from=AT,
        reader_roles=(Role.VIEWER,),
    )


@pytest.mark.parametrize("bad", [False, 0, "", []])
@pytest.mark.parametrize("boundary", ["prepare", "ingestor"])
def test_falsey_invalid_ingestion_config_is_not_a_default(bad: object, boundary: str) -> None:
    store = InMemoryDocumentStore()
    with pytest.raises(InvalidInputError):
        if boundary == "prepare":
            prepare_document(metadata(), b"alpha", cast(IngestionConfig, bad))
        else:
            DocumentIngestor(store, cast(IngestionConfig, bad))
    assert store.document_count == 0


@pytest.mark.parametrize("bad", [False, 0, ""])
def test_falsey_fake_measurement_is_not_a_scripted_default(bad: object) -> None:
    model = EmbeddingModel(provider="fake", name="synthetic", revision="v1", dimensions=2)
    with pytest.raises(InvalidInputError):
        FakeEmbeddingProvider(model, {"alpha": (1.0, 0.0)}, usage=cast(Usage, bad))


@pytest.mark.asyncio
async def test_fake_uses_validated_model_at_runtime_boundary() -> None:
    model = EmbeddingModel(provider="fake", name="synthetic", revision="v1", dimensions=2)
    provider = FakeEmbeddingProvider(
        cast(EmbeddingModel, model.model_dump()), {"alpha": (1.0, 0.0)}
    )
    response = await provider.embed(EmbeddingRequest(model=model, inputs=("alpha",)))
    assert response.model == model and response.vectors[0].values == (1.0, 0.0)


@pytest.mark.parametrize("header", ["fingerprint", "chunk_count"])
@pytest.mark.parametrize("operation", ["search", "resolve", "snapshot"])
def test_corrupt_memory_headers_fail_before_exposing_body(header: str, operation: str) -> None:
    store = InMemoryDocumentStore()
    store.publish(prepare_document(metadata(), b"alpha beta"))
    reader = Principal(
        user_id="reader",
        tenant_id="a",
        roles=(Role.VIEWER,),
        scopes=("rag:read",),
        policy_version="p1",
    )
    ref = store.search("alpha", reader, AT)[0].citation
    key = ("a", "policy", "v1")
    record = store._versions[key]
    store._versions[key] = (
        replace(record, fingerprint="0" * 64)
        if header == "fingerprint"
        else replace(record, chunk_count=0)
    )
    with pytest.raises(VerificationFailedError):
        if operation == "search":
            store.search("alpha", reader, AT)
        elif operation == "resolve":
            store.resolve(ref, reader, AT)
        else:
            store.snapshot(reader, AT, 10)
