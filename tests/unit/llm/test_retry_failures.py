"""P1-07: malformed provider boundaries, late failure and retry stopping behavior."""

import asyncio
from decimal import Decimal
from typing import cast

import pytest

from aegis.core.contracts import Usage
from aegis.core.errors import (
    InternalError,
    OperationTimeoutError,
    ProviderUnavailableError,
    VerificationFailedError,
)
from aegis.core.llm import ModelMessage, ModelRequest, ModelResponse, RetryPolicy
from aegis.llm.fake import FakeCompletion, FakeLLMProvider
from aegis.llm.retry import RetryingLLMProvider


def request(timeout: float = 10.0) -> ModelRequest:
    return ModelRequest(
        model="synthetic",
        messages=(ModelMessage(role="user", content="private prompt"),),
        timeout_seconds=timeout,
    )


def valid_response() -> ModelResponse:
    return ModelResponse(
        provider="fake",
        model="synthetic",
        messages=(ModelMessage(role="assistant", content="result"),),
        usage=Usage(
            llm_calls=1, input_tokens=3, output_tokens=2, total_tokens=5, cost_usd=Decimal("0.01")
        ),
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("mutation", ["none", "role", "empty", "model", "usage", "extra"])
async def test_malformed_provider_success_is_terminal_and_accounted(mutation: str) -> None:
    response = valid_response()
    observed: object = response
    if mutation == "none":
        observed = None
    if mutation == "role":
        observed = response.model_copy(
            update={"messages": (ModelMessage(role="user", content="SYNTHETIC_PRIVATE_CANARY"),)}
        )
    if mutation == "empty":
        observed = response.model_copy(update={"messages": ()})
    if mutation == "model":
        observed = response.model_copy(update={"model": "bad model"})
    if mutation == "usage":
        observed = response.model_copy(update={"usage": Usage.model_construct(total_tokens=-1)})
    if mutation == "extra":
        observed = {**response.model_dump(), "private": "SYNTHETIC_PRIVATE_CANARY"}
    calls = 0
    delays: list[float] = []

    class Broken:
        async def generate(self, incoming: ModelRequest) -> ModelResponse:
            nonlocal calls
            calls += 1
            return cast(ModelResponse, observed)

    async def sleep(delay: float) -> None:
        delays.append(delay)

    with pytest.raises(VerificationFailedError) as caught:
        await RetryingLLMProvider(Broken(), sleep=sleep).generate(request())
    assert calls == 1 and delays == []
    assert caught.value.usage is not None and caught.value.usage.llm_calls == 1
    assert len(caught.value.attempts) == 1
    assert caught.value.attempts[0].error_code == "VERIFICATION_FAILED"
    assert caught.value.retryable is False
    if mutation not in {"none", "usage"}:
        assert caught.value.usage.total_tokens == 5
    else:
        assert caught.value.usage.total_tokens is None
    assert "SYNTHETIC_PRIVATE_CANARY" not in str(caught.value.to_dict())


@pytest.mark.asyncio
async def test_invalid_failure_usage_stops_retry_without_losing_dispatch_accounting() -> None:
    fake = FakeLLMProvider(
        [
            ProviderUnavailableError(
                retryable=True, usage=Usage.model_construct(cost_usd=Decimal("-1"))
            ),
            FakeCompletion(text="must not retry malformed accounting"),
        ]
    )
    with pytest.raises(VerificationFailedError) as caught:
        await RetryingLLMProvider(fake).generate(request())
    assert len(fake.requests) == 1
    assert caught.value.usage == Usage(llm_calls=1)
    assert len(caught.value.attempts) == 1


@pytest.mark.asyncio
async def test_unexpected_provider_exception_is_safe_terminal_and_counted() -> None:
    calls = 0

    class Broken:
        async def generate(self, incoming: ModelRequest) -> ModelResponse:
            nonlocal calls
            calls += 1
            raise RuntimeError("SYNTHETIC_PRIVATE_CANARY")

    with pytest.raises(InternalError) as caught:
        await RetryingLLMProvider(Broken()).generate(request())
    assert calls == 1
    assert caught.value.usage == Usage(llm_calls=1)
    assert caught.value.attempts[0].error_code == "INTERNAL_ERROR"
    assert "SYNTHETIC_PRIVATE_CANARY" not in str(caught.value.to_dict())
    assert caught.value.__cause__ is None


@pytest.mark.asyncio
async def test_expired_deadline_before_first_dispatch_has_zero_calls() -> None:
    times = iter((100.0, 101.0))
    fake = FakeLLMProvider([FakeCompletion(text="must not dispatch")])
    with pytest.raises(OperationTimeoutError) as caught:
        await RetryingLLMProvider(fake, clock=lambda: next(times)).generate(request(1.0))
    assert fake.requests == ()
    assert caught.value.usage == Usage(llm_calls=0)
    assert caught.value.attempts == ()


@pytest.mark.asyncio
async def test_timeout_after_retry_keeps_prior_measurements_and_cancels_active_attempt() -> None:
    calls = 0
    cleaned = asyncio.Event()

    class Provider:
        async def generate(self, incoming: ModelRequest) -> ModelResponse:
            nonlocal calls
            calls += 1
            if calls == 1:
                raise ProviderUnavailableError(retryable=True, usage=valid_response().usage)
            try:
                await asyncio.Event().wait()
            finally:
                cleaned.set()
            raise AssertionError("unreachable")

    provider = RetryingLLMProvider(Provider(), RetryPolicy(base_delay_seconds=0.001))
    with pytest.raises(OperationTimeoutError) as caught:
        await asyncio.wait_for(provider.generate(request(0.05)), timeout=1)
    assert calls == 2 and cleaned.is_set()
    assert caught.value.usage == Usage(llm_calls=2)
    assert caught.value.attempts[0].usage.total_tokens == 5
    assert caught.value.attempts[1].error_code == "TIMEOUT"


@pytest.mark.asyncio
async def test_cancellation_in_active_attempt_propagates_without_retry() -> None:
    started, cleaned = asyncio.Event(), asyncio.Event()
    calls = 0

    class Provider:
        async def generate(self, incoming: ModelRequest) -> ModelResponse:
            nonlocal calls
            calls += 1
            started.set()
            try:
                await asyncio.Event().wait()
            finally:
                cleaned.set()
            raise AssertionError("unreachable")

    task = asyncio.create_task(RetryingLLMProvider(Provider()).generate(request()))
    await asyncio.wait_for(started.wait(), 1)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert calls == 1 and cleaned.is_set()


@pytest.mark.asyncio
async def test_remaining_timeout_subtracts_failed_call_duration_and_backoff() -> None:
    now = [100.0]
    timeouts: list[float] = []

    class Provider:
        async def generate(self, incoming: ModelRequest) -> ModelResponse:
            timeouts.append(incoming.timeout_seconds)
            now[0] += 1.0
            if len(timeouts) == 1:
                raise ProviderUnavailableError(retryable=True, usage=valid_response().usage)
            return valid_response()

    async def sleep(delay: float) -> None:
        now[0] += delay

    result = await RetryingLLMProvider(Provider(), clock=lambda: now[0], sleep=sleep).generate(
        request()
    )
    assert timeouts == [10.0, 8.75]
    assert result.usage.total_tokens == 10
    assert result.usage.cost_usd == Decimal("0.02")
