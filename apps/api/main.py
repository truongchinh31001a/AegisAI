"""HTTP composition root with independent liveness and Ollama readiness."""

import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager, suppress
from typing import Literal

import httpx
from fastapi import FastAPI
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ValidationError

from aegis.core.config import Settings
from aegis.core.errors import AegisError
from apps.ollama_runtime import OllamaReadiness, configured_runtime


class HealthResponse(BaseModel):
    """Public liveness response, independent of any external service."""

    status: Literal["ok"] = "ok"
    service: str
    version: str


def create_app(
    settings: Settings | None = None,
    *,
    runtime_factory: Callable[
        [httpx.AsyncClient, Settings], Awaitable[OllamaReadiness]
    ] = configured_runtime,
) -> FastAPI:
    """Build an isolated application with injectable configuration."""
    config = settings if settings is not None else Settings()
    runtime: OllamaReadiness | None = None
    state = "not_started"
    error_code: str | None = None

    async def initialize(client: httpx.AsyncClient) -> None:
        nonlocal runtime, state, error_code
        try:
            runtime = await runtime_factory(client, config)
            await runtime.warmup()
            state = "ready"
        except AegisError as error:
            state, error_code = "failed", error.code.value
        except ValidationError:
            state, error_code = "failed", "VERIFICATION_FAILED"

    @asynccontextmanager
    async def lifespan(application: FastAPI) -> AsyncIterator[None]:
        nonlocal runtime, state, error_code
        runtime, error_code = None, None
        if config.llm_provider != "ollama":
            state = "unsupported_provider"
            yield
            return
        state = "warming"
        async with httpx.AsyncClient(
            base_url=str(config.ollama_base_url),
            trust_env=False,
            follow_redirects=False,
            transport=httpx.AsyncHTTPTransport(retries=0),
        ) as client:
            task = asyncio.create_task(initialize(client))
            try:
                yield
            finally:
                task.cancel()
                with suppress(asyncio.CancelledError):
                    await task
                runtime, state = None, "not_started"

    application = FastAPI(title=config.app_name, version=config.app_version, lifespan=lifespan)

    @application.get("/health", response_model=HealthResponse)
    def health() -> HealthResponse:
        return HealthResponse(service=config.app_name, version=config.app_version)

    @application.get("/ready")
    async def ready() -> JSONResponse:
        nonlocal state, error_code
        available = runtime is not None and await runtime.is_ready()
        if state == "ready" and not available:
            state = "failed"
            error_code = runtime.report.error_code if runtime is not None else None
        return JSONResponse(
            status_code=200 if available else 503,
            content={"status": "ready" if available else state, "error_code": error_code},
        )

    return application


app = create_app()
