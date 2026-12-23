"""API-owned Ollama recovery loop, separate from one-shot warm-up and HTTP routes."""

import asyncio
from collections.abc import Awaitable, Callable
from contextlib import suppress
from time import monotonic
from typing import Literal, TypedDict

import httpx
from pydantic import ValidationError

from aegis.core.config import Settings
from aegis.core.errors import (
    AegisError,
    InternalError,
    OperationTimeoutError,
    ProviderUnavailableError,
    VerificationFailedError,
)
from apps.ollama_runtime import OllamaReadiness, configured_runtime

type RuntimeFactory = Callable[[httpx.AsyncClient, Settings], Awaitable[OllamaReadiness]]
type RecoveryStatus = Literal["not_started", "warming", "ready", "failed", "unsupported_provider"]


class RecoveryInfo(TypedDict):
    retry_count: int
    retry_in_progress: bool
    next_retry_in_seconds: float | None


def _safe_failure(error: Exception) -> AegisError:
    if isinstance(error, AegisError):
        return error
    if isinstance(error, TimeoutError):
        return OperationTimeoutError(retryable=True)
    if isinstance(error, ValidationError):
        return VerificationFailedError()
    return InternalError()


class OllamaRecovery:
    """One writer warms models; concurrent readers share a cancellable metadata probe.

    Retry indefinitely at a capped rate, with a separate bounded deadline for
    each attempt. Once selected, model identities/digests stay pinned until the
    API restarts. Recovery never pulls models, starts daemons or replays questions.
    """

    def __init__(
        self,
        settings: Settings,
        runtime_factory: RuntimeFactory = configured_runtime,
        *,
        clock: Callable[[], float] = monotonic,
    ) -> None:
        self.settings = settings
        self.runtime_factory = runtime_factory
        self.status: RecoveryStatus = "not_started"
        self.error_code: str | None = None
        self._clock = clock
        self._retry_count = 0
        self._retrying = False
        self._wake_at: float | None = None
        self._runtime: OllamaReadiness | None = None
        self._probe: asyncio.Task[tuple[bool, str | None]] | None = None

    def recovery_info(self) -> RecoveryInfo:
        """Report the current recovery episode, without exposing host wall-clock time."""
        remaining = (
            max(0.0, self._wake_at - self._clock())
            if self.status == "failed" and self._wake_at is not None
            else None
        )
        return {
            "retry_count": self._retry_count,
            "retry_in_progress": self._retrying,
            "next_retry_in_seconds": round(remaining, 3) if remaining is not None else None,
        }

    async def _wait(self, delay: float, sleep: Callable[[float], Awaitable[None]]) -> None:
        self._wake_at = self._clock() + delay
        try:
            await sleep(delay)
        finally:
            self._wake_at = None

    def invalidate(self, error: AegisError) -> None:
        if self.status == "ready":
            self.status, self.error_code = "failed", error.code.value

    async def _check(self, runtime: OllamaReadiness) -> tuple[bool, str | None]:
        try:
            available = await runtime.is_ready()
            return available, (
                None
                if available
                else runtime.report.error_code or ProviderUnavailableError.code.value
            )
        except Exception as error:
            return False, _safe_failure(error).code.value

    async def is_ready(self) -> bool:
        runtime = self._runtime
        if self.status != "ready" or runtime is None:
            return False
        if self._probe is None or self._probe.done():
            self._probe = asyncio.create_task(self._check(runtime))
        # Cancelling an HTTP reader must not cancel the shared worker/readers' probe.
        available, error_code = await asyncio.shield(self._probe)
        if self.status != "ready" or runtime is not self._runtime:
            return False
        if not available:
            self.status, self.error_code = "failed", error_code
        return available

    async def _warmup(self, client: httpx.AsyncClient) -> None:
        # Include inventory validation in the attempt deadline, not just inference.
        async with asyncio.timeout(self.settings.ollama_warmup_total_seconds):
            candidate = await self.runtime_factory(client, self.settings)
            runtime = self._runtime
            if runtime is None:
                self._runtime = runtime = candidate
            elif candidate is not runtime and (
                candidate.generation_model != runtime.generation_model
                or candidate.generation_digest != runtime.generation_digest
                or candidate.embedding_model != runtime.embedding_model
            ):
                raise VerificationFailedError()
            # Use the fresh candidate so restored metadata alone cannot reuse the
            # previous attempt's successful inference after an observed failure.
            if (await candidate.warmup()).status != "ready":
                raise VerificationFailedError()
            self._runtime = candidate

    async def run(
        self,
        client: httpx.AsyncClient,
        *,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self._runtime, self._probe = None, None
        self._retry_count, self._retrying, self._wake_at = 0, False, None
        initial_attempted = False
        delay = self.settings.ollama_recovery_poll_seconds
        try:
            while True:
                if not await self.is_ready():
                    self.status, self.error_code = "warming", None
                    self._retrying = initial_attempted
                    if self._retrying:
                        self._retry_count += 1
                    initial_attempted = True
                    # A failed reader may have returned while an older shared probe
                    # still runs. Finish it before mutating the same warm-up report.
                    if self._probe is not None:
                        await asyncio.shield(self._probe)
                        self._probe = None
                    try:
                        await self._warmup(client)
                    except Exception as error:
                        self.status = "failed"
                        self._retrying = False
                        self.error_code = _safe_failure(error).code.value
                        await self._wait(delay, sleep)
                        delay = min(delay * 2, self.settings.ollama_recovery_max_backoff_seconds)
                        continue
                    self.status, self.error_code = "ready", None
                    self._retry_count, self._retrying = 0, False
                delay = self.settings.ollama_recovery_poll_seconds
                await self._wait(delay, sleep)
        finally:
            self.status, self.error_code = "not_started", None
            self._retry_count, self._retrying, self._wake_at = 0, False, None
            if self._probe is not None:
                self._probe.cancel()
                with suppress(asyncio.CancelledError):
                    await self._probe
                self._probe = None
            self._runtime = None
