"""Embedding-space identities, bounded batches and provider-independent port."""

from typing import Annotated, Protocol, Self

from pydantic import Field, StringConstraints, model_validator

from aegis.core.contracts import Contract, Identifier, Usage

type EmbeddingText = Annotated[
    str, StringConstraints(strict=True, min_length=1, max_length=16384, pattern=r"\S")
]
type Coordinate = Annotated[float, Field(strict=True, allow_inf_nan=False)]


class EmbeddingModel(Contract):
    provider: Identifier
    name: Identifier
    revision: Identifier
    dimensions: Annotated[int, Field(strict=True, ge=1, le=4096)]


class EmbeddingVector(Contract):
    values: Annotated[tuple[Coordinate, ...], Field(min_length=1, max_length=4096, repr=False)]

    @model_validator(mode="after")
    def nonzero(self) -> Self:
        if not any(value != 0 for value in self.values):
            raise ValueError("A zero vector has no cosine direction")
        return self


class EmbeddingRequest(Contract):
    model: EmbeddingModel
    inputs: Annotated[tuple[EmbeddingText, ...], Field(min_length=1, max_length=32, repr=False)]
    timeout_seconds: Annotated[float, Field(strict=True, gt=0, le=180)] = 30.0

    @model_validator(mode="after")
    def bounded_characters(self) -> Self:
        if sum(map(len, self.inputs)) > 131072:
            raise ValueError("Embedding batch is too large")
        return self


class EmbeddingResponse(Contract):
    model: EmbeddingModel
    vectors: Annotated[tuple[EmbeddingVector, ...], Field(min_length=1, max_length=32, repr=False)]
    usage: Usage

    @model_validator(mode="after")
    def consistent_space(self) -> Self:
        if any(len(vector.values) != self.model.dimensions for vector in self.vectors):
            raise ValueError("Embedding dimension differs from the configured space")
        if (
            self.usage.llm_calls != 1
            or self.usage.tool_calls not in {None, 0}
            or self.usage.output_tokens not in {None, 0}
        ):
            raise ValueError("Embedding response must represent one non-generative model call")
        if (
            self.usage.input_tokens is not None
            and self.usage.total_tokens is not None
            and self.usage.input_tokens != self.usage.total_tokens
        ):
            raise ValueError("Embedding totals cannot include generated tokens")
        return self


class EmbeddingProvider(Protocol):
    """Exactly one attempt per embed call; caller owns routing/budgets/retries."""

    async def embed(self, request: EmbeddingRequest) -> EmbeddingResponse: ...
