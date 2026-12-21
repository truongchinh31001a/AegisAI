"""Native /api/embed adapter; explicit embedding space, no chat-model fallback."""

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import httpx
from pydantic import BaseModel, ConfigDict, ValidationError

from aegis.core.config import Settings
from aegis.core.contracts import Identifier, Usage, validate_contract
from aegis.core.embeddings import (
    EmbeddingModel,
    EmbeddingRequest,
    EmbeddingResponse,
    EmbeddingVector,
)
from aegis.core.errors import (
    ForbiddenError,
    InvalidInputError,
    OperationTimeoutError,
    ProviderUnavailableError,
    VerificationFailedError,
)
from aegis.core.json import parse_json
from apps.ollama_drain import DrainingEmbeddingProvider, drain_scope


class _WireResponse(BaseModel):
    model_config = ConfigDict(extra="ignore", hide_input_in_errors=True)
    model: Identifier
    embeddings: tuple[tuple[float, ...], ...]
    error: object = None


def _usage(payload: object) -> Usage:
    count = payload.get("prompt_eval_count") if isinstance(payload, dict) else None
    tokens = (
        count if isinstance(count, int) and not isinstance(count, bool) and count >= 0 else None
    )
    return Usage(
        llm_calls=1, tool_calls=0, input_tokens=tokens, output_tokens=0, total_tokens=tokens
    )


class OllamaEmbeddingProvider:
    """Revision is app-supplied provenance; this API cannot attest a model digest."""

    def __init__(self, client: httpx.AsyncClient, model: EmbeddingModel) -> None:
        self._client = client
        self._model = validate_contract(EmbeddingModel, model).model_copy(deep=True)
        if self._model.provider != "ollama":
            raise InvalidInputError()

    async def embed(self, request: EmbeddingRequest) -> EmbeddingResponse:
        request = validate_contract(EmbeddingRequest, request).model_copy(deep=True)
        if request.model != self._model:
            raise InvalidInputError()
        usage = Usage(llm_calls=1, tool_calls=0, output_tokens=0)
        try:
            async with asyncio.timeout(request.timeout_seconds):
                response = await self._client.post(
                    "/api/embed",
                    json={
                        "model": self._model.name,
                        "input": list(request.inputs),
                        "dimensions": self._model.dimensions,
                        "truncate": False,
                    },
                    timeout=request.timeout_seconds,
                    follow_redirects=False,
                )
            try:
                payload = parse_json(response.text)
            except (ValueError, InvalidInputError):
                response.raise_for_status()
                raise VerificationFailedError(usage=usage) from None
            usage = _usage(payload)
            response.raise_for_status()
            wire = _WireResponse.model_validate(payload)
            if (
                wire.model != self._model.name
                or wire.error is not None
                or len(wire.embeddings) != len(request.inputs)
            ):
                raise VerificationFailedError(usage=usage)
            # Validate original JSON coordinates before Pydantic can coerce strings/bools.
            embeddings = payload.get("embeddings") if isinstance(payload, dict) else None
            if not isinstance(embeddings, list) or any(
                not isinstance(row, list) or any(type(value) not in {int, float} for value in row)
                for row in embeddings
            ):
                raise VerificationFailedError(usage=usage)
            return EmbeddingResponse(
                model=self._model,
                vectors=tuple(EmbeddingVector(values=tuple(row)) for row in wire.embeddings),
                usage=usage,
            )
        except (httpx.TimeoutException, TimeoutError):
            raise OperationTimeoutError(retryable=True, usage=usage) from None
        except httpx.HTTPStatusError as error:
            status = error.response.status_code
            if status in {401, 403}:
                raise ForbiddenError(usage=usage) from None
            if status in {400, 404, 413, 422}:
                raise InvalidInputError(usage=usage) from None
            if status == 408:
                raise OperationTimeoutError(retryable=True, usage=usage) from None
            raise ProviderUnavailableError(
                retryable=status == 429 or status >= 500, usage=usage
            ) from None
        except httpx.RequestError:
            raise ProviderUnavailableError(retryable=True, usage=usage) from None
        except (ValidationError, ValueError, TypeError):
            raise VerificationFailedError(usage=usage) from None


@asynccontextmanager
async def ollama_embedding_provider(
    settings: Settings, model: EmbeddingModel
) -> AsyncIterator[DrainingEmbeddingProvider]:
    async with httpx.AsyncClient(
        base_url=str(settings.ollama_base_url), trust_env=False, follow_redirects=False
    ) as client:
        async with drain_scope(settings.ollama_drain_timeout_seconds) as gate:
            yield DrainingEmbeddingProvider(OllamaEmbeddingProvider(client, model), gate)
