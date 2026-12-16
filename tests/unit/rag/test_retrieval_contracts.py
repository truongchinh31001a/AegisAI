import hashlib
from datetime import UTC, datetime, timedelta, timezone

import pytest
from pydantic import ValidationError

from aegis.core.contracts import Role
from aegis.core.errors import InvalidInputError
from aegis.core.rag import (
    Citation,
    DocumentMetadata,
    EvidenceChunk,
    IngestionConfig,
    PreparedDocument,
    ReadGrants,
    RetrievalQuery,
)
from aegis.rag import prepare_document
from aegis.rag.retrieval import evidence, rank_documents

AT = datetime(2026, 1, 1, tzinfo=UTC)


def document(identity: str, text: str = "alpha beta", version: str = "v1") -> PreparedDocument:
    metadata = DocumentMetadata(
        tenant_id="a",
        document_id=identity,
        version=version,
        title="Private title",
        source_ref="fixture:private-source",
        media_type="text/plain",
        effective_from=AT,
        reader_roles=(Role.VIEWER,),
    )
    return prepare_document(
        metadata, text.encode(), IngestionConfig(chunk_size_chars=16, overlap_chars=0)
    )


def test_lexical_score_counts_distinct_terms_not_repetition() -> None:
    docs = [document("b", "alpha alpha"), document("a", "alpha beta")]
    hits = rank_documents(docs, "alpha alpha beta", 5)
    assert [hit.citation.document_id for hit in hits] == ["a", "b"]
    assert [hit.score for hit in hits] == [2, 1]
    assert all(hit.score > 0 for hit in hits)


def test_lexical_normalization_matches_unicode_without_altering_evidence() -> None:
    text = "CHÍNH sách"
    hit = rank_documents([document("a", text)], "chi\u0301nh SÁCH", 5)[0]
    assert hit.score == 2
    assert hit.chunk.text == text
    assert hit.citation.checksum == hashlib.sha256(text.encode()).hexdigest()


@pytest.mark.parametrize("query", [" ", "!!!", "___", "🙂"])
def test_query_without_word_terms_is_not_a_match_all(query: str) -> None:
    with pytest.raises(InvalidInputError):
        rank_documents([document("a")], query, 5)


def test_tie_order_is_independent_of_publication_order_and_k_is_respected() -> None:
    docs = [document("c"), document("b"), document("a")]
    first = rank_documents(docs, "alpha", 2)
    second = rank_documents(reversed(docs), "alpha", 2)
    assert first == second
    assert [hit.citation.document_id for hit in first] == ["a", "b"]
    assert rank_documents(docs, "no-match", 5) == ()


def test_citation_round_trip_binds_document_and_exact_chunk() -> None:
    doc = document("a")
    hit = evidence(doc, doc.chunks[0], 1)
    assert EvidenceChunk.model_validate_json(hit.model_dump_json()) == hit
    assert Citation.model_validate_json(hit.citation.model_dump_json()) == hit.citation
    assert hit.citation.version == "v1"
    assert hit.citation.document_fingerprint == doc.fingerprint
    assert "alpha beta" not in repr(hit)
    assert "Private title" not in repr(hit)
    assert "private-source" not in repr(hit)
    assert evidence(doc, doc.chunks[0]).score is None


@pytest.mark.parametrize("mutation", ["checksum", "chunk_id", "body"])
def test_evidence_contract_rejects_inconsistent_citation_or_text(mutation: str) -> None:
    doc = document("a")
    payload = evidence(doc, doc.chunks[0], 1).model_dump(mode="python")
    if mutation == "checksum":
        payload["citation"]["checksum"] = "0" * 64
    if mutation == "chunk_id":
        payload["citation"]["chunk_id"] = "wrong"
    if mutation == "body":
        payload["chunk"]["text"] = "ALPHA BETA"
    with pytest.raises(ValidationError):
        EvidenceChunk.model_validate(payload)


@pytest.mark.parametrize(
    "updates",
    [
        {"query": ""},
        {"query": " "},
        {"query": 1},
        {"query": "x" * 4097},
        {"k": 0},
        {"k": 51},
        {"k": True},
        {"k": "5"},
        {"as_of": datetime(2026, 1, 1)},
        {"as_of": 0},
        {"as_of": "2026-01-01T00:00:00Z"},
    ],
)
def test_query_contract_rejects_invalid_bounds_and_nonaware_read_points(
    updates: dict[str, object],
) -> None:
    with pytest.raises(ValidationError):
        RetrievalQuery.model_validate({"query": "alpha", "as_of": AT, **updates})


def test_read_point_and_grants_are_canonical() -> None:
    offset = timezone(timedelta(hours=7))
    query = RetrievalQuery(query="alpha", as_of=datetime(2026, 1, 1, 7, tzinfo=offset))
    assert query.as_of == AT and query.as_of.utcoffset() == timedelta(0)
    assert RetrievalQuery.model_validate_json(query.model_dump_json()) == query
    grants = ReadGrants(reader_roles=(Role.VIEWER, Role.VIEWER), reader_user_ids=("b", "a", "b"))
    assert grants.reader_roles == (Role.VIEWER,)
    assert grants.reader_user_ids == ("a", "b")


def test_overflowing_read_point_is_validation_error() -> None:
    with pytest.raises(ValidationError):
        RetrievalQuery(
            query="alpha",
            as_of=datetime(9999, 12, 31, 23, 59, tzinfo=timezone(timedelta(hours=-1))),
        )
