"""HTTP composition root with liveness, Ollama readiness and a local Q&A demo."""

import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager, suppress
from typing import Literal

import httpx
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import HTMLResponse, JSONResponse
from pydantic import BaseModel, ValidationError

from aegis.core.config import Settings
from aegis.core.errors import (
    AegisError,
    ErrorCode,
    InvalidInputError,
    OperationTimeoutError,
    ProviderUnavailableError,
    VerificationFailedError,
)
from aegis.core.llm import ModelMessage, ModelRequest, ModelResponse
from apps.api.demo import DEMO_HTML
from apps.api.qa import (
    ASK_TIMEOUT_SECONDS,
    DEMO_NOTICE,
    MAX_OUTPUT_TOKENS,
    AskRequest,
    AskResponse,
    ContextPolicy,
    ContextUsage,
)
from apps.llm import generate
from apps.ollama_recovery import OllamaRecovery, RuntimeFactory
from apps.ollama_runtime import configured_runtime


class HealthResponse(BaseModel):
    """Public liveness response, independent of any external service."""

    status: Literal["ok"] = "ok"
    service: str
    version: str


def create_app(
    settings: Settings | None = None,
    *,
    runtime_factory: RuntimeFactory = configured_runtime,
    answer_generator: Callable[[Settings, ModelRequest], Awaitable[ModelResponse]] = generate,
) -> FastAPI:
    """Build an isolated application with injectable configuration."""
    config = settings if settings is not None else Settings()
    recovery = OllamaRecovery(config, runtime_factory)

    @asynccontextmanager
    async def lifespan(application: FastAPI) -> AsyncIterator[None]:
        if config.llm_provider != "ollama":
            recovery.status = "unsupported_provider"
            yield
            return
        recovery.status = "warming"
        async with httpx.AsyncClient(
            base_url=str(config.ollama_base_url),
            trust_env=False,
            follow_redirects=False,
            transport=httpx.AsyncHTTPTransport(retries=0),
        ) as client:
            task = asyncio.create_task(recovery.run(client))
            try:
                yield
            finally:
                task.cancel()
                with suppress(asyncio.CancelledError):
                    await task

    application = FastAPI(title=config.app_name, version=config.app_version, lifespan=lifespan)

    @application.get("/health", response_model=HealthResponse)
    def health() -> HealthResponse:
        return HealthResponse(service=config.app_name, version=config.app_version)

    @application.get("/ready")
    async def ready() -> JSONResponse:
        available = await recovery.is_ready()
        return JSONResponse(
            status_code=200 if available else 503,
            content={
                "status": "ready" if available else recovery.status,
                "error_code": recovery.error_code,
                "recovery": recovery.recovery_info(),
                "context_policy": ContextPolicy(
                    window_tokens=config.ollama_context_tokens
                ).model_dump(),
            },
        )

    @application.exception_handler(RequestValidationError)
    async def invalid_request(request: Request, error: RequestValidationError) -> JSONResponse:
        # Avoid reflecting prompts or undeclared credentials in validation responses.
        return JSONResponse(status_code=422, content={"error": InvalidInputError().to_dict()})

    @application.get("/demo", response_class=HTMLResponse)
    async def demo() -> HTMLResponse:
        return HTMLResponse(DEMO_HTML)

    @application.post("/ask", response_model=AskResponse, description=DEMO_NOTICE)
    async def ask(payload: AskRequest) -> AskResponse | JSONResponse:
        try:
            # Includes readiness, retries and generation in one HTTP request deadline.
            async with asyncio.timeout(ASK_TIMEOUT_SECONDS):
                if not await recovery.is_ready():
                    raise ProviderUnavailableError(retryable=True)
                result = ModelResponse.model_validate(
                    await answer_generator(
                        config,
                        ModelRequest(
                            model=config.llm_model,
                            messages=(
                                ModelMessage(
                                    role="system",
                                    content=(
                                        "Trả lời bằng tiếng Việt, ngắn gọn và rõ ràng. "
                                        "Nếu không biết hoặc thiếu dữ liệu, hãy nói rõ. "
                                        "Bạn không có quyền truy cập tài liệu, dữ liệu BNPL "
                                        "hoặc công cụ trong demo này."
                                    ),
                                ),
                                *(
                                    ModelMessage(role=message.role, content=message.content)
                                    for message in payload.history
                                ),
                                ModelMessage(role="user", content=payload.question),
                            ),
                            max_output_tokens=MAX_OUTPUT_TOKENS,
                            timeout_seconds=ASK_TIMEOUT_SECONDS,
                        ),
                    )
                )
                if result.structured_action is not None or result.model != config.llm_model:
                    raise VerificationFailedError()
                measured = None
                if result.attempts:
                    last_attempt = result.attempts[-1]
                    if last_attempt.error_code is None and last_attempt.usage.llm_calls == 1:
                        measured = last_attempt.usage
                elif result.usage.llm_calls == 1:
                    measured = result.usage
                return AskResponse(
                    answer="\n\n".join(message.content for message in result.messages),
                    provider=result.provider,
                    model=result.model,
                    usage=result.usage,
                    context_usage=ContextUsage(
                        window_tokens=config.ollama_context_tokens,
                        input_tokens=measured.input_tokens if measured else None,
                        output_tokens=measured.output_tokens if measured else None,
                    ),
                )
        except TimeoutError:
            failure: AegisError = OperationTimeoutError(retryable=True)
        except ValidationError:
            failure = VerificationFailedError()
        except AegisError as error:
            failure = error
        if failure.code == ErrorCode.PROVIDER_UNAVAILABLE:
            recovery.invalidate(failure)
        status_codes = {
            ErrorCode.INVALID_INPUT: 422,
            ErrorCode.FORBIDDEN: 403,
            ErrorCode.TIMEOUT: 504,
            ErrorCode.PROVIDER_UNAVAILABLE: 503,
            ErrorCode.BUDGET_EXCEEDED: 429,
            ErrorCode.VERIFICATION_FAILED: 502,
            ErrorCode.INTERNAL_ERROR: 500,
        }
        return JSONResponse(
            status_code=status_codes[failure.code], content={"error": failure.to_dict()}
        )

    return application


app = create_app()
