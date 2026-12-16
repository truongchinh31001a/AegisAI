import json
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path
from typing import cast

import pytest

from aegis.core.contracts import Principal, Role
from aegis.core.errors import (
    ForbiddenError,
    InternalError,
    InvalidInputError,
    VerificationFailedError,
)
from aegis.core.rag import DocumentMetadata, IngestionConfig, IngestReceipt, PreparedDocument
from aegis.rag import DocumentIngestor, InMemoryDocumentStore, prepare_document


def metadata(**changes: object) -> DocumentMetadata:
    return DocumentMetadata.model_validate(
        {
            "tenant_id": "tenant-a",
            "document_id": "policy",
            "version": "v1",
            "title": "Synthetic policy",
            "source_ref": "fixture:policy",
            "media_type": "text/plain",
            "effective_from": datetime(2026, 1, 1, tzinfo=UTC),
            **changes,
        }
    )


def principal(**changes: object) -> Principal:
    return Principal.model_validate(
        {
            "tenant_id": "tenant-a",
            "user_id": "synthetic-admin",
            "roles": [Role.ADMIN],
            "scopes": ["rag:ingest"],
            "policy_version": "unit-v1",
            **changes,
        }
    )


def test_repeated_ingestion_is_idempotent_and_new_version_keeps_original() -> None:
    store = InMemoryDocumentStore()
    ingestor = DocumentIngestor(store)
    fixtures = Path(__file__).resolve().parents[2] / "fixtures/rag"
    v1, v2 = (fixtures / "policy_v1.md").read_bytes(), (fixtures / "policy_v2.md").read_bytes()
    first_metadata = metadata(
        media_type="text/markdown", effective_until=datetime(2026, 6, 1, tzinfo=UTC)
    )
    second_metadata = metadata(
        media_type="text/markdown", version="v2", effective_from=datetime(2026, 6, 1, tzinfo=UTC)
    )
    first = ingestor.ingest(first_metadata, v1, principal())
    duplicate = ingestor.ingest(first_metadata, v1, principal())
    second = ingestor.ingest(second_metadata, v2, principal())
    assert first.created is True and duplicate.created is False and second.created is True
    assert first.model_copy(update={"created": False}) == duplicate
    assert first.chunk_ids != second.chunk_ids
    assert store.document_count == 2
    assert ingestor.ingest(first_metadata, v1, principal()) == duplicate


@pytest.mark.parametrize(
    "changes",
    [
        {"title": "Changed"},
        {"reader_roles": (Role.VIEWER,)},
        {"effective_until": datetime(2027, 1, 1, tzinfo=UTC)},
    ],
)
def test_existing_version_cannot_be_overwritten_by_metadata_changes(
    changes: dict[str, object],
) -> None:
    store = InMemoryDocumentStore()
    ingestor = DocumentIngestor(store)
    original = ingestor.ingest(metadata(), b"same source", principal())
    with pytest.raises(InvalidInputError):
        ingestor.ingest(metadata(**changes), b"same source", principal())
    assert store.document_count == 1
    assert (
        ingestor.ingest(metadata(), b"same source", principal()).fingerprint == original.fingerprint
    )


def test_changed_source_or_pipeline_configuration_requires_new_version() -> None:
    store = InMemoryDocumentStore()
    DocumentIngestor(store).ingest(metadata(), b"same source", principal())
    with pytest.raises(InvalidInputError):
        DocumentIngestor(store).ingest(metadata(), b"different source", principal())
    with pytest.raises(InvalidInputError):
        DocumentIngestor(store, IngestionConfig(chunk_size_chars=128)).ingest(
            metadata(), b"same source", principal()
        )
    assert store.document_count == 1


@pytest.mark.parametrize(
    "changes", [{"tenant_id": "tenant-b"}, {"roles": [Role.VIEWER]}, {"scopes": []}]
)
def test_denial_happens_before_parser_or_publisher(
    monkeypatch: pytest.MonkeyPatch, changes: dict[str, object]
) -> None:
    def forbidden(*args: object, **kwargs: object) -> PreparedDocument:
        raise AssertionError("Unauthorized ingestion must not parse")

    monkeypatch.setattr("aegis.rag.ingestion.prepare_document", forbidden)
    store = InMemoryDocumentStore()
    with pytest.raises(ForbiddenError):
        DocumentIngestor(store).ingest(metadata(), b"\xffnot even valid text", principal(**changes))
    assert store.document_count == 0


@pytest.mark.parametrize("source", [b"\xffinvalid", b"", b"private\x00binary", b" " * 100])
def test_parse_failure_publishes_no_partial_version(source: bytes) -> None:
    store = InMemoryDocumentStore()
    with pytest.raises(InvalidInputError):
        DocumentIngestor(store).ingest(metadata(), source, principal())
    assert store.document_count == 0


def test_chunk_limit_failure_does_not_publish_completed_prefix() -> None:
    store = InMemoryDocumentStore()
    ingestor = DocumentIngestor(
        store, IngestionConfig(chunk_size_chars=16, overlap_chars=0, max_chunks=1)
    )
    with pytest.raises(InvalidInputError):
        ingestor.ingest(metadata(), b"x" * 17, principal())
    assert store.document_count == 0


def test_concurrent_identical_ingestion_creates_exactly_one_version() -> None:
    store = InMemoryDocumentStore()
    ingestor = DocumentIngestor(store)
    with ThreadPoolExecutor(max_workers=4) as pool:
        receipts = list(
            pool.map(lambda _: ingestor.ingest(metadata(), b"same source", principal()), range(8))
        )
    assert sum(receipt.created for receipt in receipts) == 1
    assert len({receipt.fingerprint for receipt in receipts}) == 1
    assert len({receipt.chunk_ids for receipt in receipts}) == 1
    assert store.document_count == 1


def test_same_document_and_version_in_different_tenants_have_separate_identity() -> None:
    store = InMemoryDocumentStore()
    ingestor = DocumentIngestor(store)
    first = ingestor.ingest(metadata(), b"same source", principal())
    second = ingestor.ingest(
        metadata(tenant_id="tenant-b"), b"same source", principal(tenant_id="tenant-b")
    )
    assert first.chunk_ids != second.chunk_ids
    assert first.fingerprint != second.fingerprint
    assert store.document_count == 2


@pytest.mark.parametrize(
    "mutation",
    ["text", "source_checksum", "text_checksum", "fingerprint", "pipeline", "chunks", "bounds"],
)
def test_forged_bundle_cannot_reach_atomic_commit(mutation: str) -> None:
    prepared = prepare_document(metadata(), b"source data")
    if mutation == "text":
        prepared = prepared.model_copy(update={"text": "changed data"})
    if mutation == "source_checksum":
        prepared = prepared.model_copy(update={"source_checksum": "0" * 64})
    if mutation == "text_checksum":
        prepared = prepared.model_copy(update={"text_checksum": "0" * 64})
    if mutation == "fingerprint":
        prepared = prepared.model_copy(update={"fingerprint": "0" * 64})
    if mutation == "pipeline":
        prepared = prepared.model_copy(update={"pipeline_version": "unknown"})
    if mutation == "chunks":
        prepared = prepared.model_copy(
            update={"chunks": (prepared.chunks[0].model_copy(update={"checksum": "0" * 64}),)}
        )
    if mutation == "bounds":
        prepared = prepared.model_copy(
            update={"config": prepared.config.model_copy(update={"max_source_bytes": 1})}
        )
    store = InMemoryDocumentStore()
    with pytest.raises(InvalidInputError):
        store.publish(prepared)
    assert store.document_count == 0


def test_snapshots_do_not_depend_on_mutated_caller_models() -> None:
    doc = prepare_document(metadata(), b"source data")
    store = InMemoryDocumentStore()
    first = store.publish(doc)
    object.__setattr__(doc, "text", "mutated through unchecked caller operation")
    second = store.publish(prepare_document(metadata(), b"source data"))
    assert first.model_copy(update={"created": False}) == second


@pytest.mark.parametrize("wrong", [None, "identity", "chunks"])
def test_bad_publisher_receipts_are_rejected(wrong: str | None) -> None:
    class Broken:
        def publish(self, document: PreparedDocument) -> IngestReceipt:
            if wrong is None:
                return cast(IngestReceipt, None)
            receipt = InMemoryDocumentStore().publish(document)
            if wrong == "identity":
                return receipt.model_copy(update={"tenant_id": "other-tenant"})
            return receipt.model_copy(update={"chunk_ids": ("forged-chunk",)})

    with pytest.raises(VerificationFailedError):
        DocumentIngestor(Broken()).ingest(metadata(), b"source data", principal())


def test_unexpected_publisher_exception_is_a_safe_internal_error() -> None:
    class Broken:
        def publish(self, document: PreparedDocument) -> IngestReceipt:
            raise RuntimeError("SYNTHETIC_PRIVATE_CANARY")

    with pytest.raises(InternalError) as caught:
        DocumentIngestor(Broken()).ingest(metadata(), b"source data", principal())
    assert "SYNTHETIC_PRIVATE_CANARY" not in str(caught.value.to_dict())
    assert caught.value.__cause__ is None


def test_source_reference_is_metadata_not_a_fetch_instruction(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def forbidden(*args: object, **kwargs: object) -> None:
        raise AssertionError("No source URI may be fetched")

    monkeypatch.setattr("urllib.request.urlopen", forbidden)
    doc = prepare_document(
        metadata(source_ref="https://example.invalid/private"), b"supplied bytes only"
    )
    assert doc.text == "supplied bytes only"


def test_ingestion_smoke_cli_needs_no_external_service() -> None:
    output = subprocess.run(
        [sys.executable, "-m", "apps.rag_smoke"], capture_output=True, text=True, timeout=10
    )
    assert output.returncode == 0, output.stderr
    result = json.loads(output.stdout)
    assert result["document_count"] == 1
    assert result["first"]["created"] is True
    assert result["duplicate"]["created"] is False
    assert result["first"]["chunk_ids"] == result["duplicate"]["chunk_ids"]
