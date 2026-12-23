"""Offline regression checks; live GPU evidence is recorded separately."""

import asyncio
import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import httpx
import pytest

from aegis.core.config import Settings
from aegis.core.errors import AegisError, InvalidInputError, OperationTimeoutError
from apps.ollama_runtime import OllamaReadiness, configured_runtime


class Server:
    def __init__(self) -> None:
        self.settings = Settings()
        self.inference: list[dict[str, object]] = []
        self.rows = [
            {"name": self.settings.llm_model, "digest": "a" * 64, "size": 1},
            {"name": self.settings.ollama_embedding_model, "digest": "b" * 64, "size": 1},
        ]
        self.loaded = True
        self.delay = 0.0
        self.failure: str | None = None
        self.entered = asyncio.Event()

    async def __call__(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/api/tags":
            return httpx.Response(200, json={"models": self.rows})
        if path == "/api/ps":
            if self.failure == "outage":
                raise httpx.ConnectError("PRIVATE_CANARY", request=request)
            return httpx.Response(200, json={"models": self.rows if self.loaded else []})
        payload = json.loads(request.content)
        self.inference.append(payload)
        self.entered.set()
        await asyncio.sleep(self.delay)
        if self.failure == path:
            return httpx.Response(404, json={"error": "PRIVATE_CANARY"})
        if path == "/api/chat":
            return httpx.Response(
                200,
                json={
                    "model": self.settings.llm_model,
                    "done": True,
                    "done_reason": "stop",
                    "message": {
                        "role": "assistant",
                        "content": ("invalid" if self.failure == "wrong_text" else "AEGIS_LIVE_OK"),
                    },
                    "prompt_eval_count": 10,
                    "eval_count": 7,
                },
            )
        assert path == "/api/embed"
        dimensions = 2 if self.failure == "dimensions" else 1024
        return httpx.Response(
            200,
            json={
                "model": self.settings.ollama_embedding_model,
                "embeddings": [[1.0] + [0.0] * (dimensions - 1)],
                "prompt_eval_count": 10,
            },
        )


@asynccontextmanager
async def runtime(server: Server) -> AsyncIterator[OllamaReadiness]:
    async with httpx.AsyncClient(
        base_url="http://127.0.0.1:11434", transport=httpx.MockTransport(server)
    ) as client:
        yield await configured_runtime(client, server.settings)


@pytest.mark.asyncio
async def test_readiness_requires_inference_and_current_loaded_digests() -> None:
    server = Server()
    async with runtime(server) as service:
        assert not await service.is_ready()  # Loaded metadata alone cannot prove readiness.
        report = await service.warmup()
        assert report.status == "ready"
        assert report.generation_seconds is not None and report.embedding_seconds is not None
        assert len(report.usage) == 2
        assert service.embedding_model.revision == "b" * 64
        assert await service.is_ready()
        await service.warmup()
        assert len(server.inference) == 2
        assert server.inference[0]["options"]["num_predict"] == 64
        assert server.inference[0]["options"]["num_ctx"] == 8192
        assert server.inference[1]["dimensions"] == 1024
        assert server.inference[1]["truncate"] is False
        server.loaded = False
        assert not await service.is_ready()

        assert service.report.status == "failed"
        server.loaded = True
        await service.warmup()  # Explicit re-initialization can recover.
        assert len(server.inference) == 4
        server.rows[0]["digest"] = "c" * 64
        assert not await service.is_ready()


@pytest.mark.asyncio
async def test_configured_warmup_uses_the_same_context_as_generation() -> None:
    server = Server()
    server.settings = Settings(ollama_context_tokens=16384)
    async with runtime(server) as service:
        await service.warmup()
    assert server.inference[0]["options"]["num_ctx"] == 16384
    assert "options" not in server.inference[1]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "failure", ["/api/chat", "/api/embed", "wrong_text", "dimensions", "outage"]
)
async def test_warmup_failure_never_reports_ready_or_leaks_provider_details(failure: str) -> None:
    server = Server()
    server.failure = failure
    async with runtime(server) as service:
        with pytest.raises(AegisError):
            await service.warmup()
        assert not await service.is_ready()
        assert service.report.status == "failed"
        assert "PRIVATE_CANARY" not in service.report.model_dump_json()
        assert len(server.inference) == (1 if failure in {"/api/chat", "wrong_text"} else 2)


@pytest.mark.asyncio
@pytest.mark.parametrize("limit", ["step", "total"])
async def test_cold_start_deadline_is_bounded_and_is_not_retried(limit: str) -> None:
    server = Server()
    server.delay = 1
    async with runtime(server) as service:
        service.limits = service.limits.model_copy(
            update={"timeout_seconds" if limit == "step" else "total_seconds": 0.005}
        )
        with pytest.raises(OperationTimeoutError):
            await service.warmup()
        assert service.report.status == "failed"
        assert service.report.error_code == "TIMEOUT"
        assert not await service.is_ready()
        assert len(server.inference) == 1


@pytest.mark.asyncio
async def test_inference_can_exceed_normal_deadline_with_separate_warmup_budget() -> None:
    server = Server()
    server.delay = 0.02
    async with runtime(server) as service:
        service.limits = service.limits.model_copy(update={"timeout_seconds": 0.2})
        assert (await service.warmup()).status == "ready"


@pytest.mark.asyncio
async def test_cancellation_cleans_state_and_propagates_to_caller() -> None:
    server = Server()
    server.delay = 1
    async with runtime(server) as service:
        task = asyncio.create_task(service.warmup())
        await server.entered.wait()
        assert service.report.status == "warming"
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert service.report.status == "cancelled"
        assert not await service.is_ready()


@pytest.mark.asyncio
async def test_simultaneous_warmup_callers_do_not_duplicate_inference() -> None:
    server = Server()
    async with runtime(server) as service:
        reports = await asyncio.gather(service.warmup(), service.warmup())
        assert all(report.status == "ready" for report in reports)
        assert len(server.inference) == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["missing", "cloud", "duplicate", "digest"])
async def test_unusable_inventory_rejected_before_inference(failure: str) -> None:
    server = Server()
    if failure == "missing":
        server.rows.pop()
    elif failure == "cloud":
        server.rows[0]["remote_host"] = "https://cloud.example"
    elif failure == "duplicate":
        server.rows.append(server.rows[0])
    else:
        server.rows[0]["digest"] = "bad"
    with pytest.raises((AegisError, ValueError)):
        async with runtime(server):
            raise AssertionError("must not construct runtime")
    assert not server.inference


@pytest.mark.asyncio
async def test_api_liveness_stays_available_while_warming_and_readiness_detects_eviction() -> None:
    from apps.api.main import create_app

    server = Server()
    server.delay = 0.02
    async with runtime(server) as service:

        async def factory(client: httpx.AsyncClient, settings: Settings) -> OllamaReadiness:
            return service

        app = create_app(server.settings, runtime_factory=factory)
        async with app.router.lifespan_context(app):
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://test"
            ) as client:
                await server.entered.wait()
                assert (await client.get("/health")).status_code == 200
                response = await client.get("/ready")
                assert response.status_code == 503 and response.json()["status"] == "warming"
                async with asyncio.timeout(1):
                    while (await client.get("/ready")).status_code != 200:
                        await asyncio.sleep(0.005)
                server.loaded = False
                assert (await client.get("/ready")).status_code == 503
                assert (await client.get("/health")).status_code == 200


@pytest.mark.asyncio
async def test_api_initialization_error_returns_safe_503_during_recovery_backoff() -> None:
    from apps.api.main import create_app

    done = asyncio.Event()

    async def factory(client: httpx.AsyncClient, settings: Settings) -> OllamaReadiness:
        done.set()
        raise InvalidInputError()

    app = create_app(Settings(), runtime_factory=factory)
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            await done.wait()
            response = await client.get("/ready")
            assert response.status_code == 503
            data = response.json()
            assert data["status"] == "failed" and data["error_code"] == "INVALID_INPUT"
            assert data["recovery"]["retry_count"] == 0
            assert data["recovery"]["retry_in_progress"] is False
            assert 0 <= data["recovery"]["next_retry_in_seconds"] <= 5
            assert (await client.get("/health")).status_code == 200


@pytest.mark.asyncio
async def test_api_shutdown_cancels_pending_warmup() -> None:
    from apps.api.main import create_app

    server = Server()
    server.delay = 10
    async with runtime(server) as service:

        async def factory(client: httpx.AsyncClient, settings: Settings) -> OllamaReadiness:
            return service

        app = create_app(server.settings, runtime_factory=factory)
        async with app.router.lifespan_context(app):
            await server.entered.wait()
        assert service.report.status == "cancelled"
        assert not await service.is_ready()


@pytest.mark.asyncio
@pytest.mark.parametrize("provider", ["fake", "openai"])
async def test_api_does_not_claim_ollama_readiness_for_other_providers(provider: str) -> None:
    from apps.api.main import create_app

    app = create_app(Settings.model_validate({"llm_provider": provider}))
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            response = await client.get("/ready")
            assert response.status_code == 503
            assert response.json()["status"] == "unsupported_provider"
