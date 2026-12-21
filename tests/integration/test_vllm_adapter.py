"""Offline adapter regression; live pilot evidence is generated separately."""

import asyncio
import json

import httpx
import pytest
from pydantic import ValidationError

from aegis.core.config import Settings
from aegis.core.errors import (
    ForbiddenError,
    InvalidInputError,
    OperationTimeoutError,
    ProviderUnavailableError,
    VerificationFailedError,
)
from aegis.core.llm import ActionEnvelope, ModelMessage, ModelRequest
from apps.adapters.vllm import VLLMProvider


def request(**updates: object) -> ModelRequest:
    return ModelRequest.model_validate(
        {"model": "synthetic", "messages": [{"role": "user", "content": "synthetic"}], **updates}
    )


def payload() -> dict[str, object]:
    return {
        "model": "synthetic",
        "choices": [
            {"index": 0, "finish_reason": "stop", "message": {"role": "assistant", "content": "OK"}}
        ],
        "usage": {"prompt_tokens": 3, "completion_tokens": 2, "total_tokens": 5},
    }


@pytest.mark.asyncio
async def test_real_wire_shape_developer_role_schema_and_local_validation() -> None:
    calls: list[dict[str, object]] = []

    def handle(outgoing: httpx.Request) -> httpx.Response:
        body = json.loads(outgoing.content)
        calls.append(body)
        assert outgoing.url.path == "/v1/chat/completions"
        data = payload()
        if "response_format" in body:
            data["choices"][0]["message"]["content"] = (
                '{"action":{"type":"STOP","reason":"synthetic"}}'
            )
        return httpx.Response(200, json=data)

    async with httpx.AsyncClient(
        base_url="http://127.0.0.1", transport=httpx.MockTransport(handle)
    ) as client:
        provider = VLLMProvider(client)
        result = await provider.generate(
            request(messages=[ModelMessage(role="developer", content="synthetic")])
        )
        assert result.provider == "vllm" and result.usage.total_tokens == 5
        action = await provider.generate(request(output_mode="action"))
        assert action.structured_action is not None
        assert action.structured_action.type == "STOP"
    assert calls[0]["messages"][0]["role"] == "system"
    assert (
        calls[1]["response_format"]["json_schema"]["schema"] == ActionEnvelope.model_json_schema()
    )
    assert len(calls) == 2


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "failure", ["model", "length", "choices", "content", "tool", "refusal", "json", "blank_action"]
)
async def test_malformed_outputs_cannot_pass_and_available_usage_is_preserved(failure: str) -> None:
    def handle(outgoing: httpx.Request) -> httpx.Response:
        data = payload()
        if failure == "json":
            return httpx.Response(200, text="synthetic malformed JSON")
        if failure == "model":
            data["model"] = "wrong"
        elif failure == "choices":
            data["choices"] = []
        elif failure == "length":
            data["choices"][0]["finish_reason"] = "length"
        elif failure == "content":
            data["choices"][0]["message"]["content"] = None
        elif failure == "tool":
            data["choices"][0]["message"]["tool_calls"] = [{"id": "synthetic"}]
        elif failure == "refusal":
            data["choices"][0]["message"]["refusal"] = "synthetic"
        else:
            data["choices"][0]["message"]["content"] = '{"action":{"type":"STOP","reason":" "}}'
        return httpx.Response(200, json=data)

    async with httpx.AsyncClient(
        base_url="http://127.0.0.1", transport=httpx.MockTransport(handle)
    ) as client:
        with pytest.raises(VerificationFailedError) as caught:
            await VLLMProvider(client).generate(
                request(output_mode="action" if failure == "blank_action" else "text")
            )
    assert caught.value.usage is not None
    assert caught.value.usage.total_tokens == (None if failure == "json" else 5)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "status,error",
    [
        (400, InvalidInputError),
        (404, InvalidInputError),
        (401, ForbiddenError),
        (403, ForbiddenError),
        (408, OperationTimeoutError),
        (429, ProviderUnavailableError),
        (500, ProviderUnavailableError),
    ],
)
async def test_status_mapping_never_retries_or_exposes_provider_body(
    status: int, error: type[Exception]
) -> None:
    calls = 0

    def handle(outgoing: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(status, text="PRIVATE_CANARY")

    async with httpx.AsyncClient(
        base_url="http://127.0.0.1", transport=httpx.MockTransport(handle)
    ) as client:
        with pytest.raises(error) as caught:
            await VLLMProvider(client).generate(request())
    assert calls == 1 and "PRIVATE_CANARY" not in str(caught.value)


@pytest.mark.asyncio
async def test_timeout_and_cancel_propagate_without_retry() -> None:
    entered = asyncio.Event()

    async def handle(outgoing: httpx.Request) -> httpx.Response:
        entered.set()
        await asyncio.sleep(10)
        raise AssertionError("must not finish")

    async with httpx.AsyncClient(
        base_url="http://127.0.0.1", transport=httpx.MockTransport(handle)
    ) as client:
        provider = VLLMProvider(client)
        with pytest.raises(OperationTimeoutError):
            await provider.generate(request(timeout_seconds=0.005))
        entered.clear()
        operation = asyncio.create_task(provider.generate(request()))
        await entered.wait()
        operation.cancel()
        with pytest.raises(asyncio.CancelledError):
            await operation


@pytest.mark.parametrize(
    "url",
    [
        "https://example.com",
        "http://192.0.2.1",
        "http://user:secret@127.0.0.1",
        "http://127.0.0.1/v1",
    ],
)
def test_composition_limits_pilot_to_explicit_local_origin(url: str) -> None:
    with pytest.raises(ValidationError):
        Settings(vllm_base_url=url)
