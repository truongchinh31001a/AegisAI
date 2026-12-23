"""Bounded native inference warm-up, shared by application composition roots.

No import-time IO, downloads, daemon management, or retries. Readiness means both
adapters completed real inference and the selected model digests are still loaded.
"""

import asyncio
import json
import sys
from time import monotonic
from typing import Literal

import httpx
from pydantic import Field, ValidationError
from pydantic_settings import SettingsError

from aegis.core.config import Settings
from aegis.core.contracts import SHA256, Contract, Usage
from aegis.core.embeddings import EmbeddingModel, EmbeddingRequest
from aegis.core.errors import (
    AegisError,
    InvalidInputError,
    OperationTimeoutError,
    ProviderUnavailableError,
    VerificationFailedError,
)
from aegis.core.llm import ModelMessage, ModelRequest
from apps.adapters.ollama import OllamaProvider
from apps.adapters.ollama_embeddings import OllamaEmbeddingProvider

WARMUP_PROMPT = "Synthetic connectivity check. Reply with exactly AEGIS_LIVE_OK and nothing else."
WARMUP_INPUT = "Kiểm tra khởi động mô hình embedding bằng tiếng Việt."


class WarmupReport(Contract):
    status: Literal["not_started", "warming", "ready", "failed", "cancelled"] = "not_started"
    elapsed_seconds: float = 0.0
    generation_seconds: float | None = None
    embedding_seconds: float | None = None
    error_code: str | None = None
    usage: tuple[Usage, ...] = ()


class _LoadedModel(Contract):
    name: str
    digest: SHA256


async def _metadata(client: httpx.AsyncClient, path: str) -> dict[str, object]:
    try:
        async with asyncio.timeout(5):
            response = await client.get(path, timeout=5, follow_redirects=False)
            response.raise_for_status()
            result = response.json()
        if not isinstance(result, dict):
            raise VerificationFailedError()
        return result
    except (httpx.TimeoutException, TimeoutError):
        raise OperationTimeoutError(retryable=True) from None
    except httpx.HTTPError:
        raise ProviderUnavailableError(retryable=True) from None
    except ValueError:
        raise VerificationFailedError() from None


async def configured_runtime(client: httpx.AsyncClient, settings: Settings) -> "OllamaReadiness":
    """Resolve locally installed digests before creating an embedding space."""
    rows = (await _metadata(client, "/api/tags")).get("models")
    if not isinstance(rows, list):
        raise VerificationFailedError()
    selected: dict[str, str] = {}
    for name in (settings.llm_model, settings.ollama_embedding_model):
        matches = [row for row in rows if isinstance(row, dict) and row.get("name") == name]
        if len(matches) != 1:
            raise InvalidInputError()
        row = matches[0]
        if row.get("remote_host") or row.get("remote_model"):
            raise InvalidInputError()
        selected[name] = _LoadedModel.model_validate(
            {"name": row.get("name"), "digest": row.get("digest")}
        ).digest
    return OllamaReadiness(
        client,
        settings.llm_model,
        EmbeddingModel(
            provider="ollama",
            name=settings.ollama_embedding_model,
            revision=selected[settings.ollama_embedding_model],
            dimensions=settings.ollama_embedding_dimensions,
        ),
        generation_digest=selected[settings.llm_model],
        context_tokens=settings.ollama_context_tokens,
        timeout_seconds=settings.ollama_warmup_timeout_seconds,
        total_seconds=settings.ollama_warmup_total_seconds,
    )


class OllamaReadiness:
    def __init__(
        self,
        client: httpx.AsyncClient,
        generation_model: str,
        embedding_model: EmbeddingModel,
        *,
        generation_digest: str,
        context_tokens: int | None = None,
        timeout_seconds: float = 180.0,
        total_seconds: float = 300.0,
    ) -> None:
        self.client = client
        self.generation_model = generation_model
        self.embedding_model = embedding_model
        self.generation_digest = generation_digest
        self.context_tokens = context_tokens
        # Validate bounds even when used outside Settings (e.g. the live runner).
        self.limits = _WarmupLimits(timeout_seconds=timeout_seconds, total_seconds=total_seconds)
        self.report = WarmupReport()
        self._lock = asyncio.Lock()

    async def _loaded(self) -> bool:
        rows = (await _metadata(self.client, "/api/ps")).get("models")
        if not isinstance(rows, list):
            raise VerificationFailedError()
        return all(
            sum(
                isinstance(row, dict) and row.get("name") == name and row.get("digest") == digest
                for row in rows
            )
            == 1
            for name, digest in (
                (self.generation_model, self.generation_digest),
                (self.embedding_model.name, self.embedding_model.revision),
            )
        )

    async def is_ready(self) -> bool:
        if self.report.status != "ready":
            return False
        try:
            if await self._loaded():
                return True
            raise ProviderUnavailableError()
        except AegisError as error:
            self.report = self.report.model_copy(
                update={"status": "failed", "error_code": error.code.value}
            )
            return False

    async def warmup(self) -> WarmupReport:
        """Two sequential, bounded adapter calls; propagate errors and cancellation."""
        async with self._lock:
            if await self.is_ready():
                return self.report
            started = monotonic()
            self.report = WarmupReport(status="warming")
            usage: list[Usage] = []
            timings: dict[str, float | None] = {
                "generation_seconds": None,
                "embedding_seconds": None,
            }
            step = "generation_seconds"
            step_started = started
            try:
                async with asyncio.timeout(self.limits.total_seconds):
                    response = await OllamaProvider(
                        self.client, context_tokens=self.context_tokens
                    ).generate(
                        ModelRequest(
                            model=self.generation_model,
                            messages=(ModelMessage(role="user", content=WARMUP_PROMPT),),
                            max_output_tokens=64,
                            timeout_seconds=self.limits.timeout_seconds,
                        )
                    )
                    usage.append(response.usage)
                    if response.messages[0].content.strip() != "AEGIS_LIVE_OK":
                        raise VerificationFailedError()
                    timings[step] = monotonic() - step_started
                    step = "embedding_seconds"
                    step_started = monotonic()
                    embeddings = await OllamaEmbeddingProvider(
                        self.client, self.embedding_model
                    ).embed(
                        EmbeddingRequest(
                            model=self.embedding_model,
                            inputs=(WARMUP_INPUT,),
                            timeout_seconds=self.limits.timeout_seconds,
                        )
                    )
                    usage.append(embeddings.usage)
                    timings[step] = monotonic() - step_started
                    if not await self._loaded():
                        raise ProviderUnavailableError()
            except asyncio.CancelledError:
                self.report = WarmupReport(
                    status="cancelled", elapsed_seconds=monotonic() - started
                )
                raise
            except (AegisError, TimeoutError) as error:
                timings[step] = monotonic() - step_started
                failure = (
                    OperationTimeoutError(retryable=True)
                    if isinstance(error, TimeoutError)
                    else error
                )
                if failure.usage is not None:
                    usage.append(failure.usage)
                self.report = WarmupReport(
                    status="failed",
                    elapsed_seconds=monotonic() - started,
                    generation_seconds=timings["generation_seconds"],
                    embedding_seconds=timings["embedding_seconds"],
                    error_code=failure.code.value,
                    usage=tuple(usage),
                )
                raise failure from None
            self.report = WarmupReport(
                status="ready",
                elapsed_seconds=monotonic() - started,
                generation_seconds=timings["generation_seconds"],
                embedding_seconds=timings["embedding_seconds"],
                usage=tuple(usage),
            )
            return self.report


class _WarmupLimits(Contract):
    timeout_seconds: float = Field(default=180.0, gt=0, le=180)
    total_seconds: float = Field(default=300.0, gt=0, le=360)


async def warm_up_configured(settings: Settings) -> WarmupReport:
    if settings.llm_provider != "ollama":
        raise InvalidInputError()
    async with httpx.AsyncClient(
        base_url=str(settings.ollama_base_url),
        trust_env=False,
        follow_redirects=False,
        transport=httpx.AsyncHTTPTransport(retries=0),
    ) as client:
        runtime = await configured_runtime(client, settings)
        return await runtime.warmup()


def main() -> None:
    try:
        report = asyncio.run(warm_up_configured(Settings()))
    except (ValidationError, SettingsError):
        print(json.dumps({"status": "failed", "error_code": "INVALID_INPUT"}), file=sys.stderr)
        raise SystemExit(1) from None
    except AegisError as error:
        print(json.dumps({"status": "failed", "error_code": error.code.value}), file=sys.stderr)
        raise SystemExit(1) from None
    print(report.model_dump_json())


if __name__ == "__main__":
    main()
