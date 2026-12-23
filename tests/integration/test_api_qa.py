"""Offline HTTP coverage for the local Q&A demo and its failure boundaries."""

import asyncio
from collections.abc import AsyncIterator
from dataclasses import dataclass
from unittest.mock import AsyncMock, Mock

import httpx
import pytest
import pytest_asyncio
from fastapi import FastAPI

from aegis.core.config import Settings
from aegis.core.contracts import Usage
from aegis.core.errors import (
    AegisError,
    BudgetExceededError,
    ForbiddenError,
    InternalError,
    InvalidInputError,
    OperationTimeoutError,
    ProviderUnavailableError,
    VerificationFailedError,
)
from aegis.core.llm import ModelMessage, ModelRequest, ModelResponse, StopAction
from apps.adapters.ollama import OllamaProvider
from apps.api.main import create_app
from apps.api.qa import DEMO_NOTICE
from apps.ollama_runtime import OllamaReadiness, WarmupReport


def completion() -> ModelResponse:
    return ModelResponse(
        provider="ollama",
        model=Settings().llm_model,
        messages=(ModelMessage(role="assistant", content="Kiểm thử giúp phát hiện lỗi."),),
        usage=Usage(llm_calls=1, input_tokens=10, output_tokens=8, total_tokens=18),
    )


@dataclass
class DemoAPI:
    app: FastAPI
    client: httpx.AsyncClient
    runtime: Mock
    generator: AsyncMock


@pytest_asyncio.fixture
async def api() -> AsyncIterator[DemoAPI]:
    started = asyncio.Event()
    service = Mock(spec=OllamaReadiness)

    async def warmup() -> WarmupReport:
        started.set()
        return WarmupReport(status="ready")

    service.warmup = AsyncMock(side_effect=warmup)
    service.is_ready = AsyncMock(return_value=True)
    service.report = WarmupReport(status="ready")

    async def factory(client: httpx.AsyncClient, settings: Settings) -> OllamaReadiness:
        return service

    generator = AsyncMock(return_value=completion())
    app = create_app(Settings(), runtime_factory=factory, answer_generator=generator)
    async with app.router.lifespan_context(app):
        await started.wait()
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            yield DemoAPI(app, client, service, generator)


@pytest.mark.asyncio
async def test_ask_returns_unverified_text_usage_and_pinned_model(api: DemoAPI) -> None:
    response = await api.client.post("/ask", json={"question": "  Kiểm thử là gì?  "})
    assert response.status_code == 200
    data = response.json()
    assert data["answer"] == completion().messages[0].content
    assert data["verification_status"] == "unverified"
    assert data["notice"] == DEMO_NOTICE
    assert data["usage"]["total_tokens"] == 18
    settings, request = api.generator.call_args.args
    assert request.model == settings.llm_model
    assert request.messages[-1] == ModelMessage(role="user", content="Kiểm thử là gì?")
    assert request.messages[0].role == "system"
    assert request.output_mode == "text"
    assert request.max_output_tokens == 512
    assert request.timeout_seconds == 90
    api.generator.assert_awaited_once()


@pytest.mark.asyncio
async def test_ask_uses_native_adapter_without_model_network_or_gpu(api: DemoAPI) -> None:
    calls: list[dict[str, object]] = []

    def ollama(request: httpx.Request) -> httpx.Response:
        import json

        assert request.url.path == "/api/chat"
        calls.append(json.loads(request.content))
        return httpx.Response(
            200,
            json={
                "model": Settings().llm_model,
                "done": True,
                "done_reason": "stop",
                "message": {"role": "assistant", "content": "Xin chào!"},
                "prompt_eval_count": 10,
                "eval_count": 4,
            },
        )

    async with httpx.AsyncClient(
        base_url="http://ollama.test", transport=httpx.MockTransport(ollama)
    ) as client:

        async def generate(settings: Settings, request: ModelRequest) -> ModelResponse:
            return await OllamaProvider(client).generate(request)

        api.generator.side_effect = generate
        response = await api.client.post("/ask", json={"question": "Xin chào"})
    assert response.status_code == 200
    assert response.json()["answer"] == "Xin chào!"
    assert len(calls) == 1
    assert calls[0]["stream"] is False


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "payload",
    [
        {},
        {"question": ""},
        {"question": " \n\t "},
        {"question": "x" * 4001},
        {"question": 42},
        {"question": None},
        {"question": ["hello"]},
        {"question": "hello", "model": "untrusted-model"},
        {"question": "hello", "tenant_id": "other-tenant"},
        {"question": "hello", "api_key": "PRIVATE_CANARY"},
        {"question": "hello", "base_url": "http://untrusted.test"},
    ],
)
async def test_invalid_ask_is_safe_and_never_dispatches(api: DemoAPI, payload: object) -> None:
    response = await api.client.post("/ask", json=payload)
    assert response.status_code == 422
    assert response.json() == {"error": InvalidInputError().to_dict()}
    api.generator.assert_not_awaited()


@pytest.mark.asyncio
async def test_malformed_json_never_dispatches(api: DemoAPI) -> None:
    response = await api.client.post(
        "/ask", content='{"question": PRIVATE_CANARY', headers={"Content-Type": "application/json"}
    )
    assert response.status_code == 422
    assert "PRIVATE_CANARY" not in response.text
    api.generator.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("failure", "status"),
    [
        (InvalidInputError(), 422),
        (ForbiddenError(), 403),
        (OperationTimeoutError(retryable=True), 504),
        (ProviderUnavailableError(retryable=True), 503),
        (BudgetExceededError(), 429),
        (VerificationFailedError(), 502),
        (InternalError(), 500),
    ],
)
async def test_provider_failures_return_safe_http_errors(
    api: DemoAPI, failure: AegisError, status: int
) -> None:
    failure.__cause__ = RuntimeError("PRIVATE_CANARY")
    api.generator.side_effect = failure
    response = await api.client.post("/ask", json={"question": "hello"})
    assert response.status_code == status
    assert response.json() == {"error": failure.to_dict()}
    assert "PRIVATE_CANARY" not in response.text
    api.generator.assert_awaited_once()
    assert (await api.client.get("/health")).status_code == 200


@pytest.mark.asyncio
async def test_request_deadline_cancels_generation_and_returns_504(
    api: DemoAPI, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("apps.api.main.ASK_TIMEOUT_SECONDS", 0.1)
    cancelled = asyncio.Event()

    async def slow(settings: Settings, request: ModelRequest) -> ModelResponse:
        try:
            await asyncio.Event().wait()
        finally:
            cancelled.set()
        raise AssertionError("unreachable")

    api.generator.side_effect = slow
    response = await api.client.post("/ask", json={"question": "hello"})
    assert response.status_code == 504
    assert response.json()["error"]["code"] == "TIMEOUT"
    assert cancelled.is_set()
    api.generator.assert_awaited_once()


@pytest.mark.asyncio
async def test_client_cancellation_propagates_to_generator(api: DemoAPI) -> None:
    entered = asyncio.Event()
    cancelled = asyncio.Event()

    async def slow(settings: Settings, request: ModelRequest) -> ModelResponse:
        entered.set()
        try:
            await asyncio.Event().wait()
        finally:
            cancelled.set()
        raise AssertionError("unreachable")

    api.generator.side_effect = slow
    task = asyncio.create_task(api.client.post("/ask", json={"question": "hello"}))
    await entered.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert cancelled.is_set()


@pytest.mark.asyncio
async def test_evicted_models_block_generation(api: DemoAPI) -> None:
    api.runtime.is_ready.return_value = False
    api.runtime.report = WarmupReport(status="failed", error_code="PROVIDER_UNAVAILABLE")
    response = await api.client.post("/ask", json={"question": "hello"})
    assert response.status_code == 503
    api.generator.assert_not_awaited()
    assert (await api.client.get("/ready")).json()["status"] == "failed"


@pytest.mark.asyncio
@pytest.mark.parametrize("provider", ["ollama", "fake", "vllm", "openai"])
async def test_uninitialized_or_unsupported_runtime_blocks_generation(provider: str) -> None:
    generator = AsyncMock()
    app = create_app(
        Settings.model_validate({"llm_provider": provider}), answer_generator=generator
    )
    # Without lifespan, readiness has not been initialized yet.
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        assert (await client.post("/ask", json={"question": "hello"})).status_code == 503
    if provider != "ollama":
        async with app.router.lifespan_context(app):
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://test"
            ) as client:
                assert (await client.post("/ask", json={"question": "hello"})).status_code == 503
    generator.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("invalid", ["action", "model", "schema"])
async def test_invalid_generation_cannot_be_published(api: DemoAPI, invalid: str) -> None:
    result = completion()
    if invalid == "action":
        result = result.model_copy(
            update={"messages": (), "structured_action": StopAction(type="STOP", reason="stop")}
        )
    elif invalid == "model":
        result = result.model_copy(update={"model": "unrequested-model"})
    else:
        result = result.model_copy(update={"messages": ()})
    api.generator.return_value = result
    response = await api.client.post("/ask", json={"question": "hello"})
    assert response.status_code == 502
    assert response.json()["error"]["code"] == "VERIFICATION_FAILED"


@pytest.mark.asyncio
async def test_demo_and_openapi_expose_working_flow_and_experimental_status(api: DemoAPI) -> None:
    response = await api.client.get("/demo")
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/html")
    assert 'lang="vi"' in response.text
    assert "fetch('/ask'" in response.text
    assert "fetch('/ready'," in response.text
    assert 'id="check-ready"' in response.text
    assert "Mô hình phản hồi quá lâu. Bạn có thể gửi lại câu hỏi." in response.text
    assert "if (code === 'PROVIDER_UNAVAILABLE') modelReady = false" in response.text
    assert "answer.textContent = data.answer" in response.text
    assert "innerHTML" not in response.text
    assert "Chưa production-ready" in response.text
    assert "TimeoutError" in response.text
    assert "held-out" in response.text
    schema = (await api.client.get("/openapi.json")).json()
    assert schema["paths"]["/ask"]["post"]["description"] == DEMO_NOTICE
    api.generator.assert_not_awaited()
