"""Bounded generation retries with per-call, content-free usage accounting."""

import asyncio
import time
from collections.abc import Awaitable, Callable, Sequence

from pydantic import ValidationError

from aegis.core.contracts import Usage, validate_contract
from aegis.core.errors import (
    AegisError,
    ErrorCode,
    InternalError,
    OperationTimeoutError,
    VerificationFailedError,
)
from aegis.core.llm import GenerationAttempt, LLMProvider, ModelRequest, ModelResponse, RetryPolicy
from aegis.llm.validation import reported_usage


def aggregate_usage(attempts: Sequence[GenerationAttempt]) -> Usage:
    """Only report a total when every attempt supplies that measurement.

    Partial observations remain available in the attempt records. In particular,
    a failed call without token counts must not make a later success look cheaper.
    """
    if not attempts:
        return Usage(llm_calls=0)
    values: dict[str, object] = {}
    for field in Usage.model_fields:
        observed = [getattr(attempt.usage, field) for attempt in attempts]
        values[field] = (
            sum(observed) if observed and all(value is not None for value in observed) else None
        )
    # Mixed partial observations can make a token total known while its input or
    # output split remains unknown; Usage permits this without inventing a split.
    return Usage.model_validate(values)


class RetryingLLMProvider(LLMProvider):
    """Retry only explicitly transient transport/service failures.

    Each generate invocation owns its ledger and deadline, including backoff.
    The caller still owns task-wide budget reservation and persistence. Cancellation
    propagates unchanged, without dispatching another attempt.
    """

    def __init__(
        self,
        provider: LLMProvider,
        policy: RetryPolicy | None = None,
        *,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self._provider = provider
        self._policy = validate_contract(RetryPolicy, policy or RetryPolicy())
        self._clock = clock
        self._sleep = sleep

    @staticmethod
    def _failure(error: AegisError, attempts: list[GenerationAttempt]) -> AegisError:
        return type(error)(
            retryable=error.retryable,
            usage=aggregate_usage(attempts),
            attempts=tuple(attempts),
        )

    async def generate(self, request: ModelRequest) -> ModelResponse:
        # Reject before dispatch so invalid input consumes no LLM calls.
        validated = validate_contract(ModelRequest, request).model_copy(deep=True)
        deadline = self._clock() + validated.timeout_seconds
        attempts: list[GenerationAttempt] = []
        for number in range(1, self._policy.max_attempts + 1):
            remaining = deadline - self._clock()
            if remaining <= 0:
                raise self._failure(OperationTimeoutError(retryable=True), attempts) from None
            current = validated.model_copy(update={"timeout_seconds": remaining}, deep=True)
            failure: AegisError | None = None
            try:
                async with asyncio.timeout(remaining):
                    response = await self._provider.generate(current)
                try:
                    response = ModelResponse.model_validate(response)
                except ValidationError:
                    observed: object = None
                    if isinstance(response, ModelResponse):
                        observed = response.usage
                    elif isinstance(response, dict):
                        observed = response.get("usage")
                    raise VerificationFailedError(usage=reported_usage(observed)) from None
                # An injected provider may finish without yielding control to the
                # event loop's timeout callback. Still enforce the monotonic deadline
                # and retain measurements from that late completion.
                if self._clock() >= deadline:
                    raise OperationTimeoutError(retryable=True, usage=response.usage)
            except TimeoutError:
                failure = OperationTimeoutError(retryable=True)
            except AegisError as error:
                failure = error
            except Exception:
                failure = InternalError()
            else:
                usage = validate_contract(Usage, response.usage).model_copy(update={"llm_calls": 1})
                attempts.append(GenerationAttempt(attempt=number, usage=usage))
                return response.model_copy(
                    update={"usage": aggregate_usage(attempts), "attempts": tuple(attempts)}
                )

            observed_usage = reported_usage(failure.usage)
            if failure.usage is not None and observed_usage is None:
                failure = VerificationFailedError()
            usage = (observed_usage or Usage()).model_copy(update={"llm_calls": 1})
            attempts.append(GenerationAttempt(attempt=number, usage=usage, error_code=failure.code))
            transient = failure.retryable and failure.code in {
                ErrorCode.TIMEOUT,
                ErrorCode.PROVIDER_UNAVAILABLE,
            }
            delay = min(
                self._policy.base_delay_seconds * 2 ** (number - 1),
                self._policy.max_delay_seconds,
            )
            remaining = deadline - self._clock()
            if not transient or number == self._policy.max_attempts or delay >= remaining:
                raise self._failure(failure, attempts) from None
            try:
                async with asyncio.timeout(remaining):
                    await self._sleep(delay)
            except TimeoutError:
                raise self._failure(OperationTimeoutError(retryable=True), attempts) from None
        raise AssertionError("Validated retry policy always permits an attempt")
