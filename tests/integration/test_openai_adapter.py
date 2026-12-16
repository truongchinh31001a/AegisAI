import asyncio
import json
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from typing import NoReturn

import httpx
import pytest
from openai import AsyncOpenAI
from pydantic import SecretStr

from aegis.core.config import Settings
from aegis.core.errors import (
    AegisError,
    ForbiddenError,
    InvalidInputError,
    OperationTimeoutError,
    ProviderUnavailableError,
    VerificationFailedError,
)
from aegis.core.llm import ModelRequest
from apps.adapters.openai import OpenAIProvider, openai_provider


def request(**updates: object) -> ModelRequest:
    return ModelRequest.model_validate(
        {
            "model": "synthetic-model-v1",
            "messages": [
                {"role": "system", "content": "Keep instructions separate."},
                {"role": "user", "content": "  synthetic input\n  preserve whitespace  "},
            ],
            **updates,
        }
    )


def valid_body() -> dict[str, object]:
    return {
        "id": "resp_synthetic",
        "object": "response",
        "created_at": 0,
        "model": "synthetic-snapshot-v1",
        "status": "completed",
        "error": None,
        "incomplete_details": None,
        "usage": None,
        "output": [
            {
                "id": "msg_synthetic",
                "type": "message",
                "role": "assistant",
                "status": "completed",
                "content": [{"type": "output_text", "text": "Synthetic output", "annotations": []}],
            }
        ],
    }


@asynccontextmanager
async def mocked_provider(
    handler: Callable[[httpx.Request], httpx.Response],
) -> AsyncIterator[OpenAIProvider]:
    async with AsyncOpenAI(
        api_key="synthetic-secret-key-DO-NOT-LOG",
        base_url="https://api.openai.com/v1",
        max_retries=3,
        http_client=httpx.AsyncClient(transport=httpx.MockTransport(handler)),
    ) as client:
        yield OpenAIProvider(client)


@pytest.mark.asyncio
async def test_sdk_request_is_explicit_bounded_and_does_not_store_prompts() -> None:
    captured: list[httpx.Request] = []

    def handle(outgoing: httpx.Request) -> httpx.Response:
        captured.append(outgoing)
        return httpx.Response(200, json=valid_body())

    async with mocked_provider(handle) as provider:
        await provider.generate(request(max_output_tokens=64, timeout_seconds=2.0))

    assert len(captured) == 1
    outgoing = captured[0]
    body = json.loads(outgoing.content)
    assert outgoing.method == "POST"
    assert str(outgoing.url) == "https://api.openai.com/v1/responses"
    assert body["input"] == [
        {"role": "system", "content": "Keep instructions separate."},
        {"role": "user", "content": "  synthetic input\n  preserve whitespace  "},
    ]
    assert body["model"] == "synthetic-model-v1"
    assert body["max_output_tokens"] == 64
    assert body["tools"] == []
    assert body["tool_choice"] == "none"
    assert body["stream"] is False
    assert body["store"] is False
    assert body["text"] == {"format": {"type": "text"}}
    assert all(value == 2.0 for value in outgoing.extensions["timeout"].values())
    assert "synthetic-secret-key" not in outgoing.content.decode()


@pytest.mark.asyncio
async def test_action_mode_requests_json_and_validates_locally() -> None:
    captured: list[dict[str, object]] = []

    def handle(outgoing: httpx.Request) -> httpx.Response:
        captured.append(json.loads(outgoing.content))
        body = valid_body()
        body["output"][0]["content"][0]["text"] = '{"action":{"type":"STOP","reason":"done"}}'
        return httpx.Response(200, json=body)

    async with mocked_provider(handle) as provider:
        result = await provider.generate(request(output_mode="action"))
    assert captured[0]["text"] == {"format": {"type": "json_object"}}
    assert captured[0]["input"][-1]["role"] == "developer"
    assert '"required"' in captured[0]["input"][-1]["content"]
    assert result.structured_action.type == "STOP"


@pytest.mark.parametrize(
    "status,error_type,retryable,code",
    [
        (400, InvalidInputError, False, "invalid_request"),
        (401, ForbiddenError, False, "invalid_api_key"),
        (403, ForbiddenError, False, "permission_denied"),
        (404, InvalidInputError, False, "model_not_found"),
        (422, InvalidInputError, False, "invalid_request"),
        (408, OperationTimeoutError, True, "timeout"),
        (409, ProviderUnavailableError, True, "conflict"),
        (429, ProviderUnavailableError, True, "rate_limit_exceeded"),
        (429, ProviderUnavailableError, False, "insufficient_quota"),
        (500, ProviderUnavailableError, True, "server_error"),
        (503, ProviderUnavailableError, True, "unavailable"),
    ],
)
@pytest.mark.asyncio
async def test_http_errors_are_safe_typed_and_not_automatically_retried(
    status: int,
    error_type: type[AegisError],
    retryable: bool,
    code: str,
    caplog: pytest.LogCaptureFixture,
) -> None:
    attempts: list[httpx.Request] = []
    canary = "synthetic-provider-error-credential-DO-NOT-LOG"

    def handle(outgoing: httpx.Request) -> httpx.Response:
        attempts.append(outgoing)
        return httpx.Response(status, json={"error": {"message": canary, "code": code}})

    async with mocked_provider(handle) as provider:
        with pytest.raises(error_type) as caught:
            await provider.generate(request())
    assert caught.value.retryable is retryable
    assert len(attempts) == 1
    assert canary not in str(caught.value)
    assert canary not in json.dumps(caught.value.to_dict())
    assert canary not in caplog.text
    assert "synthetic-secret-key-DO-NOT-LOG" not in caplog.text
    assert caught.value.__suppress_context__


@pytest.mark.parametrize(
    "transport_error,error_type",
    [
        (httpx.ReadTimeout, OperationTimeoutError),
        (httpx.ConnectError, ProviderUnavailableError),
    ],
)
@pytest.mark.asyncio
async def test_transport_failures_are_normalized_without_retry(
    transport_error: type[httpx.RequestError], error_type: type[AegisError]
) -> None:
    attempts: list[httpx.Request] = []

    def handle(outgoing: httpx.Request) -> httpx.Response:
        attempts.append(outgoing)
        raise transport_error("synthetic sensitive diagnostic", request=outgoing)

    async with mocked_provider(handle) as provider:
        with pytest.raises(error_type) as caught:
            await provider.generate(request())
    assert caught.value.retryable is True
    assert len(attempts) == 1


@pytest.mark.parametrize(
    "updates",
    [
        {"status": "incomplete", "incomplete_details": {"reason": "max_output_tokens"}},
        {"status": "failed", "error": {"code": "server_error", "message": "private detail"}},
        {"status": "in_progress"},
        {"output": []},
        {"output": None},
        {"model": ""},
        {"output": [{"type": "function_call", "name": "forged_tool", "arguments": "{}"}]},
        {"output": [{"type": "message", "role": "user", "status": "completed", "content": []}]},
        {"usage": {"input_tokens": 4, "output_tokens": 2, "total_tokens": 99}},
        {"usage": {"input_tokens": -1, "output_tokens": 2, "total_tokens": 1}},
    ],
)
@pytest.mark.asyncio
async def test_incomplete_or_malformed_responses_are_never_usable_success(
    updates: dict[str, object],
) -> None:
    async with mocked_provider(
        lambda _: httpx.Response(200, json={**valid_body(), **updates})
    ) as provider:
        with pytest.raises(VerificationFailedError):
            await provider.generate(request())


@pytest.mark.asyncio
async def test_refusal_does_not_leak_refusal_text_or_become_a_success() -> None:
    body = valid_body()
    body["output"][0]["content"] = [{"type": "refusal", "refusal": "synthetic-private-text"}]
    async with mocked_provider(lambda _: httpx.Response(200, json=body)) as provider:
        with pytest.raises(ForbiddenError) as caught:
            await provider.generate(request())
    assert "synthetic-private-text" not in str(caught.value)


@pytest.mark.asyncio
async def test_reasoning_items_are_not_exposed() -> None:
    body = valid_body()
    body["output"].insert(
        0,
        {
            "id": "reasoning-synthetic",
            "type": "reasoning",
            "summary": [{"type": "summary_text", "text": "synthetic-private-reasoning"}],
        },
    )
    async with mocked_provider(lambda _: httpx.Response(200, json=body)) as provider:
        result = await provider.generate(request())
    assert result.messages[0].content == "Synthetic output"
    assert "synthetic-private-reasoning" not in result.model_dump_json()


@pytest.mark.parametrize("wire_body", ['{"invalid":', "[]", "null"])
@pytest.mark.asyncio
async def test_invalid_http_success_body_is_a_typed_validation_failure(wire_body: str) -> None:
    async with mocked_provider(
        lambda _: httpx.Response(200, text=wire_body, headers={"content-type": "application/json"})
    ) as provider:
        with pytest.raises(VerificationFailedError):
            await provider.generate(request())


@pytest.mark.parametrize("output_mode", ["text", "action"])
@pytest.mark.asyncio
async def test_multiple_text_parts_are_joined_without_inserting_content(output_mode: str) -> None:
    parts = ["Synthetic ", "output"]
    if output_mode == "action":
        parts = ['{"action":{"type":"STOP","reason":"synthetic ', 'split"}}']
    body = valid_body()
    body["output"][0]["content"] = [
        {"type": "output_text", "text": part, "annotations": []} for part in parts
    ]
    async with mocked_provider(lambda _: httpx.Response(200, json=body)) as provider:
        result = await provider.generate(request(output_mode=output_mode))
    if output_mode == "text":
        assert result.messages[0].content == "Synthetic output"
    else:
        assert result.structured_action.reason == "synthetic split"


@pytest.mark.asyncio
async def test_total_deadline_cancels_a_blocked_transport() -> None:
    stopped = asyncio.Event()

    async def handle(outgoing: httpx.Request) -> httpx.Response:
        try:
            await asyncio.Event().wait()
        finally:
            stopped.set()
        raise AssertionError("Blocked transport should be cancelled")

    async with AsyncOpenAI(
        api_key="synthetic-test-key",
        http_client=httpx.AsyncClient(transport=httpx.MockTransport(handle)),
    ) as client:
        with pytest.raises(OperationTimeoutError):
            await OpenAIProvider(client).generate(request(timeout_seconds=1.0))
    assert stopped.is_set()


@pytest.mark.asyncio
async def test_caller_cancellation_propagates_and_cleans_up_transport() -> None:
    started, stopped = asyncio.Event(), asyncio.Event()

    async def handle(outgoing: httpx.Request) -> httpx.Response:
        started.set()
        try:
            await asyncio.Event().wait()
        finally:
            stopped.set()
        raise AssertionError("Cancelled transport must not complete")

    async with AsyncOpenAI(
        api_key="synthetic-test-key",
        http_client=httpx.AsyncClient(transport=httpx.MockTransport(handle)),
    ) as client:
        task = asyncio.create_task(OpenAIProvider(client).generate(request()))
        await asyncio.wait_for(started.wait(), timeout=2)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    assert stopped.is_set()


@pytest.mark.parametrize("key", [None, "", "   "])
@pytest.mark.asyncio
async def test_missing_configuration_fails_before_constructing_a_client(
    monkeypatch: pytest.MonkeyPatch, key: str | None
) -> None:
    def unexpected_client(**kwargs: object) -> NoReturn:
        raise AssertionError("No client should be allocated for missing credentials")

    monkeypatch.setattr("apps.adapters.openai.AsyncOpenAI", unexpected_client)
    settings = Settings(openai_api_key=SecretStr(key) if key is not None else None)
    with pytest.raises(InvalidInputError):
        async with openai_provider(settings):
            raise AssertionError("Missing configuration must not yield a provider")


@pytest.mark.asyncio
async def test_composition_helper_owns_and_closes_its_client(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clients: list[AsyncOpenAI] = []

    def build_client(
        *, api_key: str, max_retries: int, base_url: str, timeout: float
    ) -> AsyncOpenAI:
        assert max_retries == 0
        assert base_url == "https://api.openai.com/v1"
        client = AsyncOpenAI(
            api_key=api_key,
            max_retries=max_retries,
            base_url=base_url,
            timeout=timeout,
            http_client=httpx.AsyncClient(
                transport=httpx.MockTransport(lambda _: httpx.Response(200, json=valid_body()))
            ),
        )
        clients.append(client)
        return client

    monkeypatch.setattr("apps.adapters.openai.AsyncOpenAI", build_client)
    async with openai_provider(Settings(openai_api_key=SecretStr("synthetic-key"))) as provider:
        assert (await provider.generate(request())).messages
        assert not clients[0].is_closed()
    assert clients[0].is_closed()
