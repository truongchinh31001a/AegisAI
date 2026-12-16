import math

import pytest
from pydantic import ValidationError

from aegis.core.contracts import Usage
from aegis.core.embeddings import (
    EmbeddingModel,
    EmbeddingRequest,
    EmbeddingResponse,
    EmbeddingVector,
)
from aegis.core.errors import InvalidInputError, VerificationFailedError
from aegis.core.hybrid import HybridConfig
from aegis.rag.embeddings import FakeEmbeddingProvider
from aegis.rag.hybrid import cosine

MODEL = EmbeddingModel(provider="fake", name="synthetic", revision="r1", dimensions=2)


@pytest.mark.parametrize(
    "values", [(), (0.0, 0.0), (float("nan"), 1.0), (float("inf"), 1.0), (True, 1.0), ("1", 1.0)]
)
def test_vector_rejects_invalid_coordinates(values: tuple[object, ...]) -> None:
    with pytest.raises(ValidationError):
        EmbeddingVector.model_validate({"values": values})


@pytest.mark.parametrize(
    "changes",
    [
        {"dimensions": 0},
        {"dimensions": 4097},
        {"dimensions": True},
        {"provider": ""},
        {"name": "has space"},
        {"revision": ""},
    ],
)
def test_space_identity_is_explicit_and_bounded(changes: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        EmbeddingModel.model_validate({**MODEL.model_dump(), **changes})


@pytest.mark.parametrize(
    "changes",
    [
        {"inputs": ()},
        {"inputs": (" ",)},
        {"inputs": ("a",) * 33},
        {"inputs": ("a" * 16385,)},
        {"inputs": ("a" * 16384,) * 9},
        {"timeout_seconds": 0.0},
        {"timeout_seconds": float("nan")},
        {"timeout_seconds": 181.0},
    ],
)
def test_request_bounds(changes: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        EmbeddingRequest.model_validate({"model": MODEL, "inputs": ("a",), **changes})


@pytest.mark.parametrize(
    "usage",
    [
        Usage(),
        Usage(llm_calls=0),
        Usage(llm_calls=2),
        Usage(llm_calls=1, tool_calls=1),
        Usage(llm_calls=1, output_tokens=1),
    ],
)
def test_embedding_response_is_exactly_one_non_generative_call(usage: Usage) -> None:
    with pytest.raises(ValidationError):
        EmbeddingResponse(model=MODEL, vectors=(EmbeddingVector(values=(1.0, 0.0)),), usage=usage)


@pytest.mark.parametrize(
    "changes",
    [
        {"max_candidate_chunks": 0},
        {"candidate_limit": 51},
        {"batch_size": 33},
        {"max_batch_chars": 131073},
        {"max_embedding_calls": 0},
        {"max_cache_entries": -1},
        {"timeout_seconds": float("inf")},
        {"min_similarity": -1.0},
        {"dense_weight": 0.0},
        {"lexical_weight": float("nan")},
        {"rrf_constant": 0},
    ],
)
def test_hybrid_config_bounds(changes: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        HybridConfig.model_validate({"model": MODEL, **changes})


@pytest.mark.parametrize(
    "left,right,expected",
    [
        ((1.0, 0.0), (0.0, 1.0), 0.0),
        ((1.0, 0.0), (-1.0, 0.0), -1.0),
        ((1e308, 1e308), (1e-308, 1e-308), 1.0),
        ((5e-324, 0.0), (1e308, 0.0), 1.0),
        ((3.0, 4.0), (6.0, 8.0), 1.0),
    ],
)
def test_cosine_is_scale_stable(
    left: tuple[float, ...], right: tuple[float, ...], expected: float
) -> None:
    actual = cosine(EmbeddingVector(values=left), EmbeddingVector(values=right))
    assert math.isfinite(actual) and actual == pytest.approx(expected)


def test_cosine_rejects_dimension_mismatch() -> None:
    with pytest.raises(VerificationFailedError):
        cosine(EmbeddingVector(values=(1.0,)), EmbeddingVector(values=(1.0, 0.0)))


@pytest.mark.parametrize("vectors", [{"a": (0.0, 0.0)}, {"a": (1.0,)}, {"a": (float("nan"), 1.0)}])
def test_fake_rejects_invalid_script(vectors: dict[str, tuple[float, ...]]) -> None:
    with pytest.raises(InvalidInputError):
        FakeEmbeddingProvider(MODEL, vectors)


def test_content_and_vectors_are_hidden_from_repr() -> None:
    request = EmbeddingRequest(model=MODEL, inputs=("PRIVATE_CANARY",))
    assert "PRIVATE_CANARY" not in repr(request)
    assert "123.45" not in repr(EmbeddingVector(values=(123.45,)))


def test_embedding_response_rejects_inconsistent_total_with_unknown_output() -> None:
    with pytest.raises(ValidationError):
        EmbeddingResponse(
            model=MODEL,
            vectors=(EmbeddingVector(values=(1.0, 0.0)),),
            usage=Usage(llm_calls=1, input_tokens=2, total_tokens=3),
        )
