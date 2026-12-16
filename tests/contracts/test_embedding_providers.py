"""Same embedding contract against fake and the real Ollama HTTP translation, offline."""

import asyncio
import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import httpx
import pytest

from aegis.core.embeddings import EmbeddingModel, EmbeddingProvider, EmbeddingRequest
from aegis.core.errors import (
    ForbiddenError,
    InvalidInputError,
    OperationTimeoutError,
    ProviderUnavailableError,
    VerificationFailedError,
)
from aegis.rag.embeddings import FakeEmbeddingProvider
from apps.adapters.ollama_embeddings import OllamaEmbeddingProvider


def model(provider: str) -> EmbeddingModel:
    return EmbeddingModel(provider=provider, name="synthetic-embed", revision="r1", dimensions=2)


@asynccontextmanager
async def provider(kind: str) -> AsyncIterator[tuple[EmbeddingProvider, EmbeddingModel]]:
    space = model(kind)
    if kind == "fake":
        yield FakeEmbeddingProvider(space, {"a": (1.0, 0.0), "b": (0.0, 1.0)}), space
    else:

        def respond(request: httpx.Request) -> httpx.Response:
            body = json.loads(request.content)
            assert request.url.path == "/api/embed"
            assert body == {
                "model": space.name,
                "input": ["a", "b"],
                "dimensions": 2,
                "truncate": False,
            }
            return httpx.Response(
                200, json={"model": space.name, "embeddings": [[1.0, 0.0], [0.0, 1.0]]}
            )

        async with httpx.AsyncClient(
            base_url="http://synthetic.test", transport=httpx.MockTransport(respond)
        ) as client:
            yield OllamaEmbeddingProvider(client, space), space


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["fake", "ollama"])
async def test_order_dimension_identity_and_unknown_measurements(kind: str) -> None:
    async with provider(kind) as (adapter, space):
        response = await adapter.embed(EmbeddingRequest(model=space, inputs=("a", "b")))
        assert response.model == space
        assert [vector.values for vector in response.vectors] == [(1.0, 0.0), (0.0, 1.0)]
        assert response.usage.llm_calls == 1 and response.usage.output_tokens == 0
        assert response.usage.input_tokens is None and response.usage.cost_usd is None


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["fake", "ollama"])
@pytest.mark.parametrize(
    "field,value", [("revision", "r2"), ("name", "other"), ("dimensions", 3), ("provider", "other")]
)
async def test_model_space_mismatch_fails_before_dispatch(
    kind: str, field: str, value: object
) -> None:
    async with provider(kind) as (adapter, space):
        with pytest.raises(InvalidInputError):
            await adapter.embed(
                EmbeddingRequest(model=space.model_copy(update={field: value}), inputs=("a",))
            )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "patch",
    [
        {"model": "wrong"},
        {"embeddings": []},
        {"embeddings": [[1.0]]},
        {"embeddings": [[1.0, 0.0], [1.0, 0.0]]},
        {"embeddings": [[0.0, 0.0]]},
        {"embeddings": [["1", 0.0]]},
        {"embeddings": [[True, 0.0]]},
        {"embeddings": None},
        {"error": "PRIVATE_CANARY"},
    ],
)
async def test_ollama_rejects_malformed_response_with_safe_error(patch: dict[str, object]) -> None:
    payload = {
        "model": "synthetic-embed",
        "embeddings": [[1.0, 0.0]],
        "prompt_eval_count": 9,
        **patch,
    }
    async with httpx.AsyncClient(
        base_url="http://synthetic.test",
        transport=httpx.MockTransport(lambda _: httpx.Response(200, json=payload)),
    ) as client:
        with pytest.raises(VerificationFailedError) as error:
            await OllamaEmbeddingProvider(client, model("ollama")).embed(
                EmbeddingRequest(model=model("ollama"), inputs=("a",))
            )
    assert error.value.usage.input_tokens == 9
    assert "PRIVATE_CANARY" not in str(error.value.to_dict())


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "body", ['{"embeddings": [[NaN,0]]}', '{"x":1,"x":2}', '{"x":1e999}', "PRIVATE_CANARY", "[]"]
)
async def test_ollama_strict_json(body: str) -> None:
    async with httpx.AsyncClient(
        base_url="http://synthetic.test",
        transport=httpx.MockTransport(lambda _: httpx.Response(200, text=body)),
    ) as client:
        with pytest.raises(VerificationFailedError):
            await OllamaEmbeddingProvider(client, model("ollama")).embed(
                EmbeddingRequest(model=model("ollama"), inputs=("a",))
            )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "status,error_type,retryable",
    [
        (400, InvalidInputError, False),
        (404, InvalidInputError, False),
        (413, InvalidInputError, False),
        (422, InvalidInputError, False),
        (401, ForbiddenError, False),
        (403, ForbiddenError, False),
        (408, OperationTimeoutError, True),
        (429, ProviderUnavailableError, True),
        (500, ProviderUnavailableError, True),
        (503, ProviderUnavailableError, True),
        (302, ProviderUnavailableError, False),
        (409, ProviderUnavailableError, False),
    ],
)
async def test_ollama_status_is_typed_and_never_retried(
    status: int, error_type: type[Exception], retryable: bool
) -> None:
    calls = 0

    def respond(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(
            status, text="PRIVATE_CANARY", headers={"Location": "http://forbidden.test"}
        )

    async with httpx.AsyncClient(
        base_url="http://synthetic.test",
        follow_redirects=True,
        transport=httpx.MockTransport(respond),
    ) as client:
        with pytest.raises(error_type) as error:
            await OllamaEmbeddingProvider(client, model("ollama")).embed(
                EmbeddingRequest(model=model("ollama"), inputs=("a",))
            )
    assert calls == 1 and error.value.retryable is retryable and error.value.usage.llm_calls == 1
    assert "PRIVATE_CANARY" not in str(error.value.to_dict())


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "exception,error_type",
    [(httpx.ReadTimeout, OperationTimeoutError), (httpx.ConnectError, ProviderUnavailableError)],
)
async def test_ollama_transport_error_is_safe(
    exception: type[httpx.RequestError], error_type: type[Exception]
) -> None:
    def respond(request: httpx.Request) -> httpx.Response:
        raise exception("PRIVATE_CANARY", request=request)

    async with httpx.AsyncClient(
        base_url="http://synthetic.test", transport=httpx.MockTransport(respond)
    ) as client:
        with pytest.raises(error_type) as error:
            await OllamaEmbeddingProvider(client, model("ollama")).embed(
                EmbeddingRequest(model=model("ollama"), inputs=("a",))
            )
    assert error.value.retryable and error.value.usage.llm_calls == 1


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "tokens,expected", [(None, None), (0, 0), (7, 7), (-1, None), (True, None), ("7", None)]
)
async def test_ollama_observed_usage_only(tokens: object, expected: int | None) -> None:
    async with httpx.AsyncClient(
        base_url="http://synthetic.test",
        transport=httpx.MockTransport(
            lambda _: httpx.Response(
                200,
                json={
                    "model": "synthetic-embed",
                    "embeddings": [[1.0, 0.0]],
                    "prompt_eval_count": tokens,
                },
            )
        ),
    ) as client:
        response = await OllamaEmbeddingProvider(client, model("ollama")).embed(
            EmbeddingRequest(model=model("ollama"), inputs=("a",))
        )
    assert response.usage.input_tokens == response.usage.total_tokens == expected
    assert response.usage.cost_usd is None


@pytest.mark.asyncio
async def test_adapter_deadline_and_cancellation() -> None:
    started = asyncio.Event()

    async def respond(request: httpx.Request) -> httpx.Response:
        started.set()
        await asyncio.Event().wait()
        raise AssertionError("unreachable")

    async with httpx.AsyncClient(
        base_url="http://synthetic.test", transport=httpx.MockTransport(respond)
    ) as client:
        adapter = OllamaEmbeddingProvider(client, model("ollama"))
        with pytest.raises(OperationTimeoutError):
            await adapter.embed(
                EmbeddingRequest(model=model("ollama"), inputs=("a",), timeout_seconds=0.02)
            )
        started.clear()
        task = asyncio.create_task(
            adapter.embed(EmbeddingRequest(model=model("ollama"), inputs=("a",)))
        )
        await started.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert not client.is_closed  # Injected client remains caller-owned.
