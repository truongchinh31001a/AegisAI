import asyncio
from decimal import Decimal

import pytest
from pydantic import ValidationError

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
from aegis.core.llm import GenerationAttempt, ModelMessage, ModelRequest, ModelResponse, RetryPolicy
from aegis.llm.fake import FakeCompletion, FakeLLMProvider
from aegis.llm.retry import RetryingLLMProvider


def request(timeout: float = 10.0, model: str = "synthetic") -> ModelRequest:
    return ModelRequest(
        model=model,
        messages=(ModelMessage(role="user", content="private synthetic prompt"),),
        timeout_seconds=timeout,
    )


class Clock:
    def __init__(self) -> None:
        self.now = 100.0
        self.delays: list[float] = []

    def __call__(self) -> float:
        return self.now

    async def sleep(self, delay: float) -> None:
        self.delays.append(delay)
        self.now += delay


def measurement(tokens: int, cost: str) -> Usage:
    return Usage(
        llm_calls=1,
        input_tokens=tokens,
        output_tokens=1,
        total_tokens=tokens + 1,
        cost_usd=Decimal(cost),
    )


@pytest.mark.asyncio
async def test_transient_retry_accounts_for_all_attempts_and_shrinks_deadline() -> None:
    clock = Clock()
    fake = FakeLLMProvider(
        [
            OperationTimeoutError(retryable=True, usage=measurement(2, "0.01")),
            ProviderUnavailableError(retryable=True, usage=measurement(3, "0.02")),
            FakeCompletion(text="synthetic result", usage=measurement(4, "0.03")),
        ]
    )
    response = await RetryingLLMProvider(fake, clock=clock, sleep=clock.sleep).generate(request())
    assert clock.delays == [0.25, 0.5]
    assert [item.timeout_seconds for item in fake.requests] == [10.0, 9.75, 9.25]
    assert response.usage == Usage(
        llm_calls=3, input_tokens=9, output_tokens=3, total_tokens=12, cost_usd=Decimal("0.06")
    )
    assert [attempt.error_code for attempt in response.attempts] == [
        "TIMEOUT",
        "PROVIDER_UNAVAILABLE",
        None,
    ]
    assert [attempt.attempt for attempt in response.attempts] == [1, 2, 3]
    assert ModelResponse.model_validate_json(response.model_dump_json()) == response


@pytest.mark.asyncio
@pytest.mark.parametrize("limit", [1, 2, 3, 8])
async def test_exhaustion_is_bounded_and_backoff_is_capped(limit: int) -> None:
    clock = Clock()
    fake = FakeLLMProvider([ProviderUnavailableError(retryable=True)] * (limit + 1))
    provider = RetryingLLMProvider(
        fake,
        RetryPolicy(max_attempts=limit, base_delay_seconds=0.25, max_delay_seconds=0.5),
        clock=clock,
        sleep=clock.sleep,
    )
    with pytest.raises(ProviderUnavailableError) as caught:
        await provider.generate(request())
    assert len(fake.requests) == limit
    assert clock.delays == [min(0.25 * 2**i, 0.5) for i in range(limit - 1)]
    assert caught.value.usage == Usage(llm_calls=limit)
    assert len(caught.value.attempts) == limit
    assert caught.value.retryable is True
    assert caught.value.__cause__ is None


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "error",
    [
        ForbiddenError(),
        InvalidInputError(),
        BudgetExceededError(),
        InternalError(),
        VerificationFailedError(),
        VerificationFailedError(retryable=True),
        ProviderUnavailableError(),
        OperationTimeoutError(),
    ],
)
async def test_nontransient_errors_never_retry_even_with_a_repair_hint(error: AegisError) -> None:
    clock = Clock()
    fake = FakeLLMProvider([error, FakeCompletion(text="must not dispatch")])
    with pytest.raises(type(error)) as caught:
        await RetryingLLMProvider(fake, clock=clock, sleep=clock.sleep).generate(request())
    assert len(fake.requests) == 1
    assert clock.delays == []
    assert caught.value.usage == Usage(llm_calls=1)
    assert caught.value.to_dict() == error.to_dict()


@pytest.mark.asyncio
async def test_missing_measurements_are_unknown_and_known_subtotals_remain_observable() -> None:
    clock = Clock()
    fake = FakeLLMProvider(
        [
            OperationTimeoutError(retryable=True),
            FakeCompletion(text="result", usage=measurement(5, "0.01")),
        ]
    )
    response = await RetryingLLMProvider(fake, clock=clock, sleep=clock.sleep).generate(request())
    assert response.usage == Usage(llm_calls=2)
    assert response.attempts[1].usage == measurement(5, "0.01")
    assert response.attempts[0].usage.input_tokens is None
    assert "private synthetic prompt" not in str(response.attempts)


@pytest.mark.asyncio
async def test_known_zero_is_preserved_and_cost_is_not_assumed_free() -> None:
    response = await RetryingLLMProvider(
        FakeLLMProvider(
            [
                FakeCompletion(
                    text="result", usage=Usage(input_tokens=0, output_tokens=0, total_tokens=0)
                )
            ]
        )
    ).generate(request())
    assert response.usage == Usage(llm_calls=1, input_tokens=0, output_tokens=0, total_tokens=0)
    assert response.usage.cost_usd is None


@pytest.mark.asyncio
async def test_failed_validation_preserves_spent_usage_without_retry() -> None:
    fake = FakeLLMProvider([FakeCompletion(text=" ", usage=measurement(5, "0.02"))])
    with pytest.raises(VerificationFailedError) as caught:
        await RetryingLLMProvider(fake).generate(request())
    assert caught.value.usage == measurement(5, "0.02")
    assert caught.value.attempts[0].usage == measurement(5, "0.02")
    assert set(caught.value.to_dict()) == {"code", "message", "retryable"}


@pytest.mark.asyncio
async def test_permanent_failure_after_transient_failure_preserves_both_measurements() -> None:
    clock = Clock()
    fake = FakeLLMProvider(
        [
            ProviderUnavailableError(retryable=True, usage=measurement(3, "0.01")),
            ForbiddenError(usage=measurement(4, "0.02")),
            FakeCompletion(text="must not dispatch"),
        ]
    )
    with pytest.raises(ForbiddenError) as caught:
        await RetryingLLMProvider(fake, clock=clock, sleep=clock.sleep).generate(request())
    assert len(fake.requests) == 2
    assert clock.delays == [0.25]
    assert caught.value.usage == Usage(
        llm_calls=2, input_tokens=7, output_tokens=2, total_tokens=9, cost_usd=Decimal("0.03")
    )
    assert [item.error_code for item in caught.value.attempts] == [
        "PROVIDER_UNAVAILABLE",
        "FORBIDDEN",
    ]


@pytest.mark.asyncio
async def test_repeated_calls_do_not_accumulate_a_previous_generation_ledger() -> None:
    provider = RetryingLLMProvider(
        FakeLLMProvider(
            [
                FakeCompletion(text="one", usage=measurement(1, "0.01")),
                FakeCompletion(text="two", usage=measurement(2, "0.02")),
            ]
        )
    )
    first = await provider.generate(request())
    second = await provider.generate(request())
    assert first.usage == measurement(1, "0.01")
    assert second.usage == measurement(2, "0.02")
    assert len(first.attempts) == len(second.attempts) == 1


@pytest.mark.asyncio
async def test_invalid_input_does_not_dispatch_or_record_a_call() -> None:
    fake = FakeLLMProvider([FakeCompletion(text="unused")])
    with pytest.raises(InvalidInputError) as caught:
        await RetryingLLMProvider(fake).generate(request().model_copy(update={"messages": ()}))
    assert fake.requests == ()
    assert caught.value.usage is None
    assert caught.value.attempts == ()


@pytest.mark.asyncio
async def test_no_sleep_or_retry_when_backoff_cannot_fit_remaining_deadline() -> None:
    clock = Clock()
    fake = FakeLLMProvider([ProviderUnavailableError(retryable=True)] * 3)
    with pytest.raises(ProviderUnavailableError) as caught:
        await RetryingLLMProvider(fake, clock=clock, sleep=clock.sleep).generate(request(0.25))
    assert len(fake.requests) == 1
    assert clock.delays == []
    assert caught.value.usage == Usage(llm_calls=1)


@pytest.mark.asyncio
async def test_deadline_is_rechecked_after_backoff_overshoots() -> None:
    clock = Clock()
    fake = FakeLLMProvider([ProviderUnavailableError(retryable=True)] * 3)

    async def oversleep(delay: float) -> None:
        clock.now += 11.0

    with pytest.raises(OperationTimeoutError) as caught:
        await RetryingLLMProvider(fake, clock=clock, sleep=oversleep).generate(request())
    assert len(fake.requests) == 1
    assert len(caught.value.attempts) == 1
    assert caught.value.attempts[0].error_code == "PROVIDER_UNAVAILABLE"


@pytest.mark.asyncio
async def test_real_deadline_includes_a_blocked_backoff() -> None:
    fake = FakeLLMProvider([ProviderUnavailableError(retryable=True)] * 3)

    async def blocked_sleep(delay: float) -> None:
        await asyncio.Event().wait()

    provider = RetryingLLMProvider(fake, RetryPolicy(base_delay_seconds=0.001), sleep=blocked_sleep)
    with pytest.raises(OperationTimeoutError) as caught:
        await asyncio.wait_for(provider.generate(request(0.02)), timeout=1)
    assert len(fake.requests) == 1
    assert caught.value.usage == Usage(llm_calls=1)


@pytest.mark.asyncio
async def test_real_deadline_bounds_provider_and_preserves_cancellation_cleanup() -> None:
    cancelled = asyncio.Event()

    class BlockedProvider:
        async def generate(self, request: ModelRequest) -> ModelResponse:
            try:
                await asyncio.Event().wait()
            finally:
                cancelled.set()
            raise AssertionError("unreachable")

    with pytest.raises(OperationTimeoutError) as caught:
        await asyncio.wait_for(
            RetryingLLMProvider(BlockedProvider()).generate(request(0.02)), timeout=1
        )
    assert cancelled.is_set()
    assert caught.value.usage == Usage(llm_calls=1)


@pytest.mark.asyncio
async def test_completion_after_deadline_is_timeout_but_keeps_observed_usage() -> None:
    clock = Clock()

    class LateProvider:
        async def generate(self, incoming: ModelRequest) -> ModelResponse:
            clock.now += 2.0
            return await FakeLLMProvider(
                [FakeCompletion(text="late completion", usage=measurement(2, "0.01"))]
            ).generate(incoming)

    with pytest.raises(OperationTimeoutError) as caught:
        await RetryingLLMProvider(LateProvider(), clock=clock, sleep=clock.sleep).generate(
            request(1.0)
        )
    assert caught.value.usage == measurement(2, "0.01")
    assert len(caught.value.attempts) == 1
    assert clock.delays == []


@pytest.mark.asyncio
async def test_caller_cancellation_during_backoff_does_not_retry() -> None:
    sleeping = asyncio.Event()
    fake = FakeLLMProvider([ProviderUnavailableError(retryable=True)] * 3)

    async def sleep(delay: float) -> None:
        sleeping.set()
        await asyncio.Event().wait()

    task = asyncio.create_task(RetryingLLMProvider(fake, sleep=sleep).generate(request()))
    await asyncio.wait_for(sleeping.wait(), timeout=1)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert len(fake.requests) == 1


@pytest.mark.asyncio
async def test_concurrent_generations_have_independent_usage_ledgers() -> None:
    calls: dict[str, int] = {}

    class Provider:
        async def generate(self, incoming: ModelRequest) -> ModelResponse:
            count = calls.get(incoming.model, 0) + 1
            calls[incoming.model] = count
            await asyncio.sleep(0)
            if count == 1:
                raise ProviderUnavailableError(retryable=True, usage=measurement(1, "0.01"))
            return await FakeLLMProvider(
                [FakeCompletion(text="result", usage=measurement(2, "0.02"))]
            ).generate(incoming)

    async def sleep(delay: float) -> None:
        await asyncio.sleep(0)

    provider = RetryingLLMProvider(Provider(), sleep=sleep)
    responses = await asyncio.gather(
        provider.generate(request(model="a")), provider.generate(request(model="b"))
    )
    assert calls == {"a": 2, "b": 2}
    for response in responses:
        assert response.usage.llm_calls == 2
        assert response.usage.total_tokens == 5
        assert response.usage.cost_usd == Decimal("0.03")
        assert len(response.attempts) == 2


@pytest.mark.parametrize(
    "values",
    [
        {"max_attempts": 0},
        {"max_attempts": 9},
        {"max_attempts": True},
        {"max_attempts": 1.5},
        {"base_delay_seconds": 0},
        {"base_delay_seconds": -1},
        {"max_delay_seconds": 31.0},
        {"max_delay_seconds": float("inf")},
        {"base_delay_seconds": float("nan")},
        {"base_delay_seconds": 3.0},
    ],
)
def test_retry_policy_rejects_unbounded_or_invalid_settings(values: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        RetryPolicy.model_validate(values)


def test_attempt_contract_rejects_invalid_metadata() -> None:
    with pytest.raises(ValidationError):
        GenerationAttempt(attempt=0, usage=Usage())
    with pytest.raises(ValidationError):
        GenerationAttempt.model_validate({"attempt": 1, "usage": {}, "prompt": "secret"})
