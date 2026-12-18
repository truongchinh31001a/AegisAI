"""Scripted offline embeddings. Synthetic vectors are not a semantic model benchmark."""

from collections.abc import Mapping

from aegis.core.contracts import Usage, validate_contract
from aegis.core.embeddings import (
    EmbeddingModel,
    EmbeddingRequest,
    EmbeddingResponse,
    EmbeddingVector,
)
from aegis.core.errors import InvalidInputError, ProviderUnavailableError


class FakeEmbeddingProvider:
    def __init__(
        self,
        model: EmbeddingModel,
        vectors: Mapping[str, tuple[float, ...]],
        *,
        usage: Usage | None = None,
    ) -> None:
        self._model = validate_contract(EmbeddingModel, model)
        if self._model.provider != "fake":
            raise InvalidInputError()
        self._vectors = {
            text: validate_contract(EmbeddingVector, {"values": values})
            for text, values in vectors.items()
        }
        if any(len(vector.values) != self._model.dimensions for vector in self._vectors.values()):
            raise InvalidInputError()
        self._usage = (
            usage if usage is not None else Usage(llm_calls=1, tool_calls=0, output_tokens=0)
        )
        validate_contract(
            EmbeddingResponse,
            {
                "model": self._model,
                "vectors": (EmbeddingVector(values=(1.0,) * self._model.dimensions),),
                "usage": self._usage,
            },
        )
        self._requests: list[EmbeddingRequest] = []

    @property
    def requests(self) -> tuple[EmbeddingRequest, ...]:
        """Test-only ledger containing inputs; never log it as telemetry."""
        return tuple(request.model_copy(deep=True) for request in self._requests)

    async def embed(self, request: EmbeddingRequest) -> EmbeddingResponse:
        request = validate_contract(EmbeddingRequest, request).model_copy(deep=True)
        if request.model != self._model:
            raise InvalidInputError()
        self._requests.append(request)
        if any(text not in self._vectors for text in request.inputs):
            raise ProviderUnavailableError(usage=Usage(llm_calls=1))
        return EmbeddingResponse(
            model=self._model,
            vectors=tuple(self._vectors[text] for text in request.inputs),
            usage=self._usage,
        )
