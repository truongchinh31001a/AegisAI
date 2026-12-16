import json

import pytest
from conftest import ProviderFactory

from aegis.core.contracts import Usage
from aegis.core.errors import (
    AegisError,
    ForbiddenError,
    InvalidInputError,
    OperationTimeoutError,
    ProviderUnavailableError,
    VerificationFailedError,
)
from aegis.core.llm import ModelMessage, ModelRequest, ModelResponse
from aegis.llm.fake import FakeCompletion


def model_request(**updates: object) -> ModelRequest:
    payload = {
        "model": "synthetic-model-v1",
        "messages": [{"role": "user", "content": "Summarize synthetic data."}],
        **updates,
    }
    return ModelRequest.model_validate(payload)


@pytest.mark.asyncio
async def test_text_generation_obeys_the_same_contract(
    provider_factory: ProviderFactory, measured_usage: Usage
) -> None:
    completion = FakeCompletion(text="  Synthetic result.  ", usage=measured_usage)
    async with provider_factory([completion]) as harness:
        result = await harness.provider.generate(model_request())
        assert isinstance(result, ModelResponse)
        assert result.provider in {"fake", "openai", "ollama"}
        assert result.model == "synthetic-model-v1"
        assert result.messages == (ModelMessage(role="assistant", content="  Synthetic result.  "),)
        assert result.structured_action is None
        assert result.usage.total_tokens == 6
        assert result.usage.cost_usd is None
        assert harness.count() == 1
        assert ModelResponse.model_validate_json(result.model_dump_json()) == result


@pytest.mark.asyncio
async def test_absent_usage_remains_unknown(provider_factory: ProviderFactory) -> None:
    async with provider_factory([FakeCompletion(text="Synthetic result")]) as harness:
        result = await harness.provider.generate(model_request())
        assert result.usage.llm_calls == 1
        assert result.usage.input_tokens is None
        assert result.usage.output_tokens is None
        assert result.usage.total_tokens is None
        assert result.usage.cost_usd is None


@pytest.mark.parametrize(
    "kind,payload",
    [
        ("CALL_TOOL", {"tool_name": "get_risk_summary", "arguments": {"snapshot_id": "s1"}}),
        ("RUN_CODE", {"code": "print('synthetic')"}),
        ("FINALIZE", {"result": {"summary": "synthetic", "count": 3}}),
        ("STOP", {"reason": "Evidence is unavailable"}),
    ],
)
@pytest.mark.asyncio
async def test_structured_actions_are_typed_proposals_only(
    provider_factory: ProviderFactory, kind: str, payload: dict[str, object]
) -> None:
    text = json.dumps({"action": {"type": kind, **payload}})
    async with provider_factory([FakeCompletion(text=text)]) as harness:
        result = await harness.provider.generate(model_request(output_mode="action"))
        assert result.messages == ()
        assert result.structured_action is not None
        assert result.structured_action.type == kind
        assert result.structured_action.model_dump() == {"type": kind, **payload}
        assert harness.count() == 1  # No tool, code or finalize execution occurs here.


@pytest.mark.parametrize(
    "output",
    [
        "not JSON",
        '{"action":',
        "[]",
        "null",
        '{"action":{"type":"UNKNOWN"}}',
        '{"action":{"type":"CALL_TOOL","tool_name":"test","arguments":[]}}',
        '{"action":{"type":"RUN_CODE","code":" "}}',
        '{"action":{"type":"STOP","reason":"ok","extra":true}}',
        '{"action":{"type":"FINALIZE","result":{"count":NaN}}}',
        '{"action":{"type":"STOP","reason":"first","reason":"second"}}',
        '{"action":{"type":"STOP","reason":"ok"},"unexpected":true}',
    ],
)
@pytest.mark.asyncio
async def test_invalid_action_output_is_never_success(
    provider_factory: ProviderFactory, output: str
) -> None:
    async with provider_factory([FakeCompletion(text=output)]) as harness:
        with pytest.raises(VerificationFailedError):
            await harness.provider.generate(model_request(output_mode="action"))
        assert harness.count() == 1


@pytest.mark.parametrize("output", ["", " \n\t "])
@pytest.mark.asyncio
async def test_empty_text_is_rejected(provider_factory: ProviderFactory, output: str) -> None:
    async with provider_factory([FakeCompletion(text=output)]) as harness:
        with pytest.raises(VerificationFailedError):
            await harness.provider.generate(model_request())


@pytest.mark.parametrize(
    "updates",
    [
        {"model": ""},
        {"messages": ()},
        {"max_output_tokens": 0},
        {"max_output_tokens": True},
        {"timeout_seconds": 0.0},
        {"timeout_seconds": True},
        {"timeout_seconds": float("inf")},
        {"output_mode": "unsupported"},
    ],
)
@pytest.mark.asyncio
async def test_invalid_requests_fail_before_consuming_a_completion_or_sending_http(
    provider_factory: ProviderFactory, updates: dict[str, object]
) -> None:
    unchecked = model_request().model_copy(update=updates)
    async with provider_factory([FakeCompletion(text="valid")]) as harness:
        with pytest.raises(InvalidInputError):
            await harness.provider.generate(unchecked)
        assert harness.count() == 0
        assert (await harness.provider.generate(model_request())).messages[0].content == "valid"


@pytest.mark.parametrize(
    "failure",
    [
        InvalidInputError(),
        ForbiddenError(),
        OperationTimeoutError(retryable=True),
        ProviderUnavailableError(retryable=True),
        ProviderUnavailableError(),
        VerificationFailedError(),
    ],
)
@pytest.mark.asyncio
async def test_failures_are_typed_and_make_exactly_one_attempt(
    provider_factory: ProviderFactory, failure: AegisError
) -> None:
    async with provider_factory([failure, FakeCompletion(text="next explicit request")]) as harness:
        with pytest.raises(type(failure)) as caught:
            await harness.provider.generate(model_request())
        assert caught.value.retryable == failure.retryable
        assert caught.value.code == failure.code
        assert harness.count() == 1
        result = await harness.provider.generate(model_request())
        assert result.messages[0].content == "next explicit request"
        assert harness.count() == 2


@pytest.mark.asyncio
async def test_responses_keep_actual_model_provenance(provider_factory: ProviderFactory) -> None:
    async with provider_factory(
        [FakeCompletion(text="ok", model="synthetic-snapshot-v2", response_id="response-1")]
    ) as harness:
        result = await harness.provider.generate(model_request())
        assert result.model == "synthetic-snapshot-v2"
        assert result.response_id == (None if result.provider == "ollama" else "response-1")
