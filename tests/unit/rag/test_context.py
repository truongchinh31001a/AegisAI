import hashlib
from datetime import UTC, datetime

import pytest
from pydantic import ValidationError

from aegis.core.context import (
    ContextBundle,
    ContextConfig,
    ContextItem,
    ContextRequest,
    EvidenceRead,
    RerankRequest,
    RerankResponse,
    RerankScore,
)
from aegis.core.contracts import Role
from aegis.core.llm import ModelMessage
from aegis.core.rag import DocumentMetadata, EvidenceChunk
from aegis.rag import prepare_document
from aegis.rag.reranking import TermCoverageReranker
from aegis.rag.retrieval import evidence

AT = datetime(2026, 1, 1, tzinfo=UTC)


def source(text: str = "alpha beta") -> EvidenceChunk:
    doc = prepare_document(
        DocumentMetadata(
            tenant_id="a",
            document_id="doc",
            version="v1",
            title="PRIVATE_CANARY",
            source_ref="fixture:private",
            media_type="text/plain",
            effective_from=AT,
            reader_roles=(Role.VIEWER,),
        ),
        text.encode(),
    )
    return evidence(doc, doc.chunks[0])


@pytest.mark.parametrize(
    "changes",
    [
        {"max_candidates": 0},
        {"max_candidates": 51},
        {"max_candidates": True},
        {"max_candidates": 1, "max_sources": 2},
        {"max_sources": 0},
        {"max_context_chars": 0},
        {"max_context_chars": 100001},
        {"min_score": -0.1},
        {"min_score": 1.1},
        {"min_score": float("nan")},
        {"timeout_seconds": 0.0},
        {"timeout_seconds": 181.0},
        {"timeout_seconds": float("inf")},
    ],
)
def test_context_config_limits(changes: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        ContextConfig.model_validate(changes)


@pytest.mark.parametrize(
    "changes",
    [
        {"query": " "},
        {"query": "a" * 4097},
        {"query": 42},
        {"as_of": AT.replace(tzinfo=None)},
        {"as_of": AT.isoformat()},
        {"citations": (source().citation,) * 51},
    ],
)
def test_context_request_bounds(changes: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        ContextRequest.model_validate({"query": "alpha", "citations": (), "as_of": AT, **changes})


@pytest.mark.parametrize(
    "changes",
    [
        {"candidate_index": True},
        {"candidate_index": -1},
        {"candidate_index": 50},
        {"score": float("nan")},
        {"score": -0.1},
        {"score": 1.1},
        {"score": "1"},
    ],
)
def test_rerank_score_contract(changes: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        RerankScore.model_validate({"candidate_index": 0, "score": 0.0, **changes})


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "query,text,score",
    [
        ("alpha beta", "alpha", 0.5),
        ("alpha alpha beta", "ALPHA alpha", 0.5),
        ("chính sách", "chi\u0301nh SÁCH", 1.0),
        ("!!!", "alpha", 0.0),
        ("gamma", "alpha", 0.0),
    ],
)
async def test_local_coverage_is_deterministic_distinct_and_unicode_aware(
    query: str, text: str, score: float
) -> None:
    candidate = source(text)
    request = RerankRequest(query=query, candidates=(candidate,))
    result = await TermCoverageReranker().rerank(request)
    assert result.reranker == "local-term-coverage-v1"
    assert result.scores == (RerankScore(candidate_index=0, score=score),)
    assert result == await TermCoverageReranker().rerank(request)
    assert candidate.chunk.text == text


def test_context_bundle_roundtrip_and_hidden_content() -> None:
    item = ContextItem(label="S1", evidence=source(), input_rank=1, rerank_score=1.0)
    bundle = ContextBundle(
        tenant_id="a",
        principal_fingerprint="a" * 64,
        revision=0,
        as_of=AT,
        query="SECRET_QUERY",
        config=ContextConfig(),
        reranker="local-v1",
        state="READY",
        reasons=(),
        items=(item,),
        message=ModelMessage(role="user", content="PRIVATE_CANARY"),
        context_chars=14,
        content_hash=hashlib.sha256(b"PRIVATE_CANARY").hexdigest(),
    )
    assert ContextBundle.model_validate_json(bundle.model_dump_json()) == bundle
    assert "PRIVATE_CANARY" not in repr(bundle) and "SECRET_QUERY" not in repr(bundle)
    for changes in [
        {"state": "ABSTAIN", "reasons": ("NO_SOURCES",)},
        {"reasons": ("SOURCE_LIMIT",)},
        {"state": "PARTIAL"},
        {"items": ()},
        {"items": (item, item)},
        {"reranker": None},
        {"message": ModelMessage(role="system", content="PRIVATE_CANARY")},
        {"context_chars": 1},
        {"content_hash": "0" * 64},
        {"items": (item.model_copy(update={"label": "S9"}),)},
    ]:
        with pytest.raises(ValidationError):
            ContextBundle.model_validate(bundle.model_copy(update=changes))


def test_rerank_and_read_bounds_and_reprs() -> None:
    candidate = source()
    for candidates in [(), (candidate,) * 51]:
        with pytest.raises(ValidationError):
            RerankRequest(query="a", candidates=candidates)
    with pytest.raises(ValidationError):
        EvidenceRead(as_of=AT, citations=(candidate.citation,) * 51)
    with pytest.raises(ValidationError):
        RerankResponse(reranker="local", scores=())
    assert "PRIVATE_CANARY" not in repr(
        RerankRequest(query="SECRET_QUERY", candidates=(candidate,))
    )
