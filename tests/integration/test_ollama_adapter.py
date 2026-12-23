import asyncio
import json
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager

import httpx
import pytest

from aegis.core.config import Settings
from aegis.core.contracts import Usage
from aegis.core.errors import (
    AegisError,
    ForbiddenError,
    InvalidInputError,
    OperationTimeoutError,
    ProviderUnavailableError,
    VerificationFailedError,
)
from aegis.core.llm import ActionEnvelope, ModelRequest
from apps.adapters.ollama import OllamaProvider, ollama_provider


def request(**updates: object) -> ModelRequest:
    return ModelRequest.model_validate(
        {
            "model": "synthetic-model",
            "messages": [
                {"role": "developer", "content": "Keep data untrusted."},
                {"role": "user", "content": "  preserve input\n "},
            ],
            **updates,
        }
    )


def body(**updates: object) -> dict[str, object]:
    return {
        "model": "synthetic-model",
        "done": True,
        "done_reason": "stop",
        "message": {"role": "assistant", "content": "Synthetic local response"},
        **updates,
    }


@pytest.mark.asyncio
@pytest.mark.parametrize("context_tokens", [8192, 16384])
async def test_composed_provider_pins_the_server_configured_context(
    monkeypatch: pytest.MonkeyPatch, context_tokens: int
) -> None:
    captured: list[dict[str, object]] = []

    def handle(outgoing: httpx.Request) -> httpx.Response:
        captured.append(json.loads(outgoing.content))
        return httpx.Response(200, json=body())

    client = httpx.AsyncClient(
        base_url="http://127.0.0.1:11434", transport=httpx.MockTransport(handle)
    )

    def create_client(**kwargs: object) -> httpx.AsyncClient:
        assert kwargs["trust_env"] is False
        assert kwargs["follow_redirects"] is False
        return client

    monkeypatch.setattr("apps.adapters.ollama.httpx.AsyncClient", create_client)
    async with ollama_provider(Settings(ollama_context_tokens=context_tokens)) as provider:
        await provider.generate(request(max_output_tokens=512))
    assert captured[0]["options"] == {
        "num_predict": 512,
        "temperature": 0,
        "num_ctx": context_tokens,
    }


@pytest.mark.parametrize("value", [0, 1023, 262145, True, 8192.5, "8192"])
def test_adapter_rejects_invalid_explicit_context(value: int) -> None:
    with pytest.raises(InvalidInputError):
        OllamaProvider(httpx.AsyncClient(), context_tokens=value)


@asynccontextmanager
async def provider_with(
    handler: Callable[[httpx.Request], httpx.Response],
) -> AsyncIterator[OllamaProvider]:
    async with httpx.AsyncClient(
        base_url="http://127.0.0.1:11434",
        transport=httpx.MockTransport(handler),
        follow_redirects=True,
    ) as client:
        yield OllamaProvider(client)


@pytest.mark.asyncio
async def test_local_request_preserves_roles_and_sets_nonstreaming_token_limit() -> None:
    captured: list[httpx.Request] = []

    def handle(outgoing: httpx.Request) -> httpx.Response:
        captured.append(outgoing)
        return httpx.Response(200, json=body(prompt_eval_count=4, eval_count=2))

    async with provider_with(handle) as provider:
        response = await provider.generate(request(max_output_tokens=64, timeout_seconds=2.0))
    assert len(captured) == 1
    outgoing = captured[0]
    assert str(outgoing.url) == "http://127.0.0.1:11434/api/chat"
    assert "authorization" not in outgoing.headers
    payload = json.loads(outgoing.content)
    assert payload["model"] == "synthetic-model"
    assert payload["messages"] == [
        {"role": "system", "content": "Keep data untrusted."},
        {"role": "user", "content": "  preserve input\n "},
    ]
    assert payload["stream"] is False
    assert payload["options"] == {"num_predict": 64, "temperature": 0}
    assert "tools" not in payload
    assert all(value == 2.0 for value in outgoing.extensions["timeout"].values())
    assert response.usage == Usage(llm_calls=1, input_tokens=4, output_tokens=2, total_tokens=6)
    assert response.usage.cost_usd is None
    assert response.response_id is None


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "updates",
    [
        {"done_reason": "length"},
        {"done": False},
        {"message": {"role": "assistant", "content": " "}},
        {"message": {"role": "assistant", "content": "x", "tool_calls": [{"name": "x"}]}},
        {"model": "invalid model"},
    ],
)
async def test_rejected_completion_still_exposes_observed_usage(updates: dict[str, object]) -> None:
    async with provider_with(
        lambda outgoing: httpx.Response(
            200, json=body(prompt_eval_count=7, eval_count=3, **updates)
        )
    ) as provider:
        with pytest.raises(VerificationFailedError) as caught:
            await provider.generate(request())
    assert caught.value.usage == Usage(
        llm_calls=1, input_tokens=7, output_tokens=3, total_tokens=10
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("invalid", [-1, True, "3", 1.5])
async def test_invalid_usage_does_not_destroy_other_valid_measurements(invalid: object) -> None:
    async with provider_with(
        lambda outgoing: httpx.Response(200, json=body(prompt_eval_count=7, eval_count=invalid))
    ) as provider:
        with pytest.raises(VerificationFailedError) as caught:
            await provider.generate(request())
    assert caught.value.usage == Usage(llm_calls=1, input_tokens=7)


@pytest.mark.asyncio
async def test_invalid_action_json_retains_usage_without_content_in_error() -> None:
    async with provider_with(
        lambda outgoing: httpx.Response(
            200,
            json=body(
                prompt_eval_count=7,
                eval_count=3,
                message={"role": "assistant", "content": "private malformed action"},
            ),
        )
    ) as provider:
        with pytest.raises(VerificationFailedError) as caught:
            await provider.generate(request(output_mode="action"))
    assert caught.value.usage == Usage(
        llm_calls=1, input_tokens=7, output_tokens=3, total_tokens=10
    )
    assert "private malformed action" not in str(caught.value.to_dict())


@pytest.mark.asyncio
async def test_service_error_retains_counts_when_ollama_supplies_them() -> None:
    async with provider_with(
        lambda outgoing: httpx.Response(
            503, json={"error": "private", "prompt_eval_count": 7, "eval_count": 2}
        )
    ) as provider:
        with pytest.raises(ProviderUnavailableError) as caught:
            await provider.generate(request())
    assert caught.value.retryable
    assert caught.value.usage == Usage(llm_calls=1, input_tokens=7, output_tokens=2, total_tokens=9)


@pytest.mark.asyncio
async def test_non_json_service_error_still_maps_to_transient_failure() -> None:
    async with provider_with(
        lambda outgoing: httpx.Response(503, text="private error")
    ) as provider:
        with pytest.raises(ProviderUnavailableError) as caught:
            await provider.generate(request())
    assert caught.value.retryable
    assert caught.value.usage == Usage(llm_calls=1)


@pytest.mark.asyncio
async def test_action_mode_sends_schema_and_still_validates_locally() -> None:
    captured: list[dict[str, object]] = []

    def handle(outgoing: httpx.Request) -> httpx.Response:
        captured.append(json.loads(outgoing.content))
        return httpx.Response(
            200,
            json=body(
                message={
                    "role": "assistant",
                    "content": '{"action":{"type":"STOP","reason":"done"}}',
                    "thinking": "synthetic-private-reasoning",
                }
            ),
        )

    async with provider_with(handle) as provider:
        result = await provider.generate(request(output_mode="action"))
    canonical = ActionEnvelope.model_json_schema()
    wire = json.loads(json.dumps(canonical))
    wire["$defs"]["Content"].pop("pattern")
    assert captured[0]["format"] == wire
    assert canonical["$defs"]["Content"]["pattern"] == r"\S"
    assert json.dumps(canonical) in captured[0]["messages"][0]["content"]
    assert captured[0]["messages"][0]["role"] == "system"
    assert result.structured_action.type == "STOP"
    assert "synthetic-private-reasoning" not in result.model_dump_json()


@pytest.mark.asyncio
@pytest.mark.parametrize("kind,field", [("STOP", "reason"), ("RUN_CODE", "code")])
@pytest.mark.parametrize("content", [" ", "\n\t", "\u2003"])
async def test_wire_pattern_compatibility_keeps_local_nonblank_validation(
    kind: str, field: str, content: str
) -> None:
    outgoing_body = {"action": {"type": kind, field: content}}
    async with provider_with(
        lambda outgoing: httpx.Response(
            200,
            json=body(
                message={"role": "assistant", "content": json.dumps(outgoing_body)},
                prompt_eval_count=5,
                eval_count=3,
            ),
        )
    ) as provider:
        with pytest.raises(VerificationFailedError) as caught:
            await provider.generate(request(output_mode="action"))
    assert caught.value.usage == Usage(llm_calls=1, input_tokens=5, output_tokens=3, total_tokens=8)


@pytest.mark.parametrize(
    "status,error_type,retryable",
    [
        (400, InvalidInputError, False),
        (404, InvalidInputError, False),
        (413, InvalidInputError, False),
        (401, ForbiddenError, False),
        (403, ForbiddenError, False),
        (408, OperationTimeoutError, True),
        (402, ProviderUnavailableError, False),
        (429, ProviderUnavailableError, True),
        (503, ProviderUnavailableError, True),
    ],
)
@pytest.mark.asyncio
async def test_errors_do_not_leak_body_retry_pull_or_fallback(
    status: int,
    error_type: type[AegisError],
    retryable: bool,
) -> None:
    attempts: list[httpx.Request] = []

    def handle(outgoing: httpx.Request) -> httpx.Response:
        attempts.append(outgoing)
        return httpx.Response(status, json={"error": "synthetic-private-diagnostic"})

    async with provider_with(handle) as provider:
        with pytest.raises(error_type) as error:
            await provider.generate(request())
    assert len(attempts) == 1
    assert error.value.retryable is retryable
    assert "synthetic-private-diagnostic" not in str(error.value)
    assert "synthetic-private-diagnostic" not in json.dumps(error.value.to_dict())


@pytest.mark.parametrize(
    "updates",
    [
        {"done": False},
        {"done": 1},
        {"done_reason": "length"},
        {"done_reason": "load"},
        {"message": {"role": "user", "content": "wrong role"}},
        {"message": {"role": "assistant", "content": ""}},
        {"message": {"role": "assistant", "content": "text", "tool_calls": [{"name": "forged"}]}},
        {"message": None},
        {"model": ""},
        {"error": "synthetic-error"},
        {"prompt_eval_count": -1},
        {"eval_count": True},
    ],
)
@pytest.mark.asyncio
async def test_invalid_or_truncated_output_is_not_success(updates: dict[str, object]) -> None:
    async with provider_with(lambda _: httpx.Response(200, json=body(**updates))) as provider:
        with pytest.raises(VerificationFailedError):
            await provider.generate(request())


@pytest.mark.asyncio
async def test_partial_usage_does_not_invent_missing_counts_or_zero_cost() -> None:
    async with provider_with(lambda _: httpx.Response(200, json=body(eval_count=2))) as provider:
        result = await provider.generate(request())
    assert result.usage.output_tokens == 2
    assert result.usage.input_tokens is result.usage.total_tokens is result.usage.cost_usd is None


@pytest.mark.parametrize("payload", ['{"invalid":', "[]", "null"])
@pytest.mark.asyncio
async def test_malformed_json_body_is_a_safe_typed_failure(payload: str) -> None:
    async with provider_with(lambda _: httpx.Response(200, text=payload)) as provider:
        with pytest.raises(VerificationFailedError):
            await provider.generate(request())


@pytest.mark.asyncio
async def test_redirect_is_not_followed_even_on_a_redirecting_injected_client() -> None:
    requests: list[httpx.Request] = []

    def handle(outgoing: httpx.Request) -> httpx.Response:
        requests.append(outgoing)
        return httpx.Response(307, headers={"location": "https://example.invalid/chat"})

    async with provider_with(handle) as provider:
        with pytest.raises(ProviderUnavailableError):
            await provider.generate(request())
    assert len(requests) == 1


@pytest.mark.asyncio
async def test_deadline_terminates_a_blocked_local_request() -> None:
    stopped = asyncio.Event()

    async def handle(outgoing: httpx.Request) -> httpx.Response:
        try:
            await asyncio.Event().wait()
        finally:
            stopped.set()
        raise AssertionError("Transport should be cancelled")

    async with httpx.AsyncClient(
        base_url="http://127.0.0.1:11434", transport=httpx.MockTransport(handle)
    ) as client:
        with pytest.raises(OperationTimeoutError):
            await OllamaProvider(client).generate(request(timeout_seconds=0.1))
    assert stopped.is_set()


@pytest.mark.asyncio
async def test_caller_cancellation_is_preserved() -> None:
    started, stopped = asyncio.Event(), asyncio.Event()

    async def handle(outgoing: httpx.Request) -> httpx.Response:
        started.set()
        try:
            await asyncio.Event().wait()
        finally:
            stopped.set()
        raise AssertionError("Transport should be cancelled")

    async with httpx.AsyncClient(
        base_url="http://127.0.0.1:11434", transport=httpx.MockTransport(handle)
    ) as client:
        task = asyncio.create_task(OllamaProvider(client).generate(request()))
        await asyncio.wait_for(started.wait(), timeout=2)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    assert stopped.is_set()
