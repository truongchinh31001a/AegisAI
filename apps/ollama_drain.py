"""Application-owned admission and drain; no claim of CUDA kernel preemption."""

import asyncio
import math
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from typing import TypeVar

from aegis.core.embeddings import EmbeddingProvider, EmbeddingRequest, EmbeddingResponse
from aegis.core.errors import OperationTimeoutError, ProviderUnavailableError
from aegis.core.llm import LLMProvider, ModelRequest, ModelResponse

T = TypeVar("T")


def _validate_deadline(timeout_seconds: float) -> None:
    if not math.isfinite(timeout_seconds) or not 0 < timeout_seconds <= 180:
        raise ValueError("Drain deadline must be finite and within 180 seconds")


class RequestDrain:
    """One event-loop owner; close admission atomically before waiting for leases.

    Each lease covers the entire logical operation, including retry backoff.
    Caller cancellation releases its lease; drain itself never cancels active work.
    A deadline is an explicit failure, leaving admission closed, not a graceful PASS.
    """

    def __init__(self) -> None:
        self._condition = asyncio.Condition()
        self._accepting = True
        self._tasks: set[asyncio.Task[object]] = set()

    @property
    def accepting(self) -> bool:
        return self._accepting

    @property
    def active(self) -> int:
        return len(self._tasks)

    async def is_ready(self, backend: Callable[[], Awaitable[bool]]) -> bool:
        if not self._accepting:
            return False
        available = await backend()
        # Admission can close while a metadata request is awaiting its response.
        return available and self._accepting

    async def run(self, operation: Callable[[], Awaitable[T]]) -> T:
        async def invoke() -> T:
            return await operation()

        async with self._condition:
            if not self._accepting:
                raise ProviderUnavailableError()
            task = asyncio.create_task(invoke())
            self._tasks.add(task)
        try:
            return await task
        finally:
            async with self._condition:
                self._tasks.discard(task)
                self._condition.notify_all()

    async def drain(self, timeout_seconds: float = 30.0) -> None:
        _validate_deadline(timeout_seconds)
        try:
            async with asyncio.timeout(timeout_seconds):
                async with self._condition:
                    self._accepting = False
                    await self._condition.wait_for(lambda: not self._tasks)
        except TimeoutError:
            raise OperationTimeoutError() from None

    async def abort(self) -> None:
        """Explicit non-graceful client cleanup, never represented as backend preemption."""
        async with self._condition:
            self._accepting = False
            tasks = tuple(self._tasks)
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


class DrainingLLMProvider:
    def __init__(self, provider: LLMProvider, gate: RequestDrain) -> None:
        self._provider = provider
        self.gate = gate

    async def generate(self, request: ModelRequest) -> ModelResponse:
        return await self.gate.run(lambda: self._provider.generate(request))


class DrainingEmbeddingProvider:
    def __init__(self, provider: EmbeddingProvider, gate: RequestDrain) -> None:
        self._provider = provider
        self.gate = gate

    async def embed(self, request: EmbeddingRequest) -> EmbeddingResponse:
        return await self.gate.run(lambda: self._provider.embed(request))


@asynccontextmanager
async def drain_scope(timeout_seconds: float = 30.0) -> AsyncIterator[RequestDrain]:
    _validate_deadline(timeout_seconds)
    gate = RequestDrain()
    try:
        yield gate
    finally:
        try:
            await gate.drain(timeout_seconds)
        except (OperationTimeoutError, asyncio.CancelledError):
            await gate.abort()
            raise
