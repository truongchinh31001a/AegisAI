"""Recovery uses native adapters with offline HTTP, never a real model or daemon."""

import asyncio
import json
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass, field

import httpx
import pytest

from aegis.core.config import Settings
from aegis.core.llm import ModelRequest, ModelResponse
from apps.adapters.ollama import OllamaProvider
from apps.api.main import create_app
from apps.ollama_recovery import OllamaRecovery
from apps.ollama_runtime import WARMUP_PROMPT, OllamaReadiness, configured_runtime


class Server:
    def __init__(self) -> None:
        self.online = True
        self.tags = [
            {"name": Settings().llm_model, "digest": "a" * 64},
            {"name": Settings().ollama_embedding_model, "digest": "b" * 64},
        ]
        self.loaded: dict[str, str] = {}
        self.paths: list[str] = []
        self.inference: list[str] = []
        self.fault: str | None = None
        self.inference_gate = asyncio.Event()
        self.inference_gate.set()
        self.entered = asyncio.Event()
        self.cancelled = asyncio.Event()
        self.probe_gate = asyncio.Event()
        self.probe_gate.set()
        self.probe_entered = asyncio.Event()

    async def __call__(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        self.paths.append(path)
        if not self.online:
            raise httpx.ConnectError("PRIVATE_CANARY", request=request)
        if path == "/api/tags":
            return httpx.Response(200, json={"models": self.tags})
        if path == "/api/ps":
            self.probe_entered.set()
            await self.probe_gate.wait()
            return httpx.Response(
                200,
                json={"models": [{"name": k, "digest": v} for k, v in self.loaded.items()]},
            )
        self.inference.append(path)
        self.entered.set()
        try:
            await self.inference_gate.wait()
        except asyncio.CancelledError:
            self.cancelled.set()
            raise
        payload = json.loads(request.content)
        model = payload["model"]
        self.loaded[model] = next(row["digest"] for row in self.tags if row["name"] == model)
        if path == "/api/chat":
            warmup = payload["messages"][-1]["content"] == WARMUP_PROMPT
            return httpx.Response(
                200,
                json={
                    "model": model,
                    "done": True,
                    "done_reason": "stop",
                    "message": {
                        "role": "assistant",
                        "content": (
                            "wrong marker"
                            if self.fault == "marker"
                            else "AEGIS_LIVE_OK"
                            if warmup
                            else "Synthetic answer"
                        ),
                    },
                    "prompt_eval_count": 10,
                    "eval_count": 7,
                },
            )
        assert path == "/api/embed"
        return httpx.Response(
            200,
            json={
                "model": model,
                "embeddings": [[0.0, 0.0] if self.fault == "vector" else [1.0, 0.0]],
                "prompt_eval_count": 5,
            },
        )


@dataclass
class API:
    client: httpx.AsyncClient
    runtimes: list[OllamaReadiness] = field(default_factory=list)
    factory_calls: int = 0


@asynccontextmanager
async def api(server: Server, **overrides: float) -> AsyncIterator[API]:
    config = Settings.model_validate(
        {
            "ollama_embedding_dimensions": 2,
            "ollama_recovery_poll_seconds": 0.01,
            "ollama_recovery_max_backoff_seconds": 0.04,
            **overrides,
        }
    )
    async with httpx.AsyncClient(
        base_url="http://ollama.test", transport=httpx.MockTransport(server)
    ) as native:

        async def factory(client: httpx.AsyncClient, settings: Settings) -> OllamaReadiness:
            result.factory_calls += 1
            runtime = await configured_runtime(native, settings)
            result.runtimes.append(runtime)
            return runtime

        async def generate(settings: Settings, request: ModelRequest) -> ModelResponse:
            return await OllamaProvider(native).generate(request)

        app = create_app(config, runtime_factory=factory, answer_generator=generate)
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://api.test"
        ) as client:
            result = API(client)
            async with app.router.lifespan_context(app):
                yield result


async def eventually(predicate: Callable[[], Awaitable[bool]]) -> None:
    async with asyncio.timeout(2):
        while not await predicate():
            await asyncio.sleep(0.001)


async def ready(client: httpx.AsyncClient) -> bool:
    return (await client.get("/ready")).status_code == 200


@pytest.mark.asyncio
async def test_api_started_before_ollama_recovers_and_accepts_questions() -> None:
    server = Server()
    server.online = False
    async with api(server) as service:

        async def failed() -> bool:
            return (await service.client.get("/ready")).json()["status"] == "failed"

        await eventually(failed)
        assert (await service.client.get("/health")).status_code == 200
        denied = await service.client.post("/ask", json={"question": "test"})
        assert denied.status_code == 503
        assert not server.inference
        server.online = True
        await eventually(lambda: ready(service.client))
        response = await service.client.post("/ask", json={"question": "test"})
        assert response.status_code == 200
        assert response.json()["answer"] == "Synthetic answer"
        assert service.factory_calls >= 2


@pytest.mark.asyncio
@pytest.mark.parametrize("model_index", [0, 1])
async def test_evicted_generation_or_embedding_is_rewarmed_without_api_restart(
    model_index: int,
) -> None:
    server = Server()
    async with api(server) as service:
        await eventually(lambda: ready(service.client))
        server.inference_gate.clear()
        server.entered.clear()
        del server.loaded[server.tags[model_index]["name"]]
        assert (await service.client.get("/ready")).status_code == 503
        await asyncio.wait_for(server.entered.wait(), timeout=1)
        async with asyncio.timeout(0.2):
            response = await service.client.get("/ready")
            assert response.status_code == 503 and response.json()["status"] == "warming"
            assert response.json()["recovery"] == {
                "retry_count": 1,
                "retry_in_progress": True,
                "next_retry_in_seconds": None,
            }
            assert (await service.client.get("/health")).status_code == 200
            assert (await service.client.post("/ask", json={"question": "test"})).status_code == 503
        server.inference_gate.set()
        await eventually(lambda: ready(service.client))
        assert len(server.loaded) == 2
        assert (await service.client.get("/ready")).json()["recovery"] == {
            "retry_count": 0,
            "retry_in_progress": False,
            "next_retry_in_seconds": None,
        }
        assert server.inference == ["/api/chat", "/api/embed"] * 2


@pytest.mark.asyncio
async def test_daemon_outage_after_success_recovers_without_replaying_questions() -> None:
    server = Server()
    async with api(server) as service:
        await eventually(lambda: ready(service.client))
        server.online = False
        assert (await service.client.get("/ready")).status_code == 503
        for _ in range(10):
            assert (await service.client.post("/ask", json={"question": "test"})).status_code == 503
        assert server.inference == ["/api/chat", "/api/embed"]
        server.loaded.clear()
        server.online = True
        await eventually(lambda: ready(service.client))
        assert server.inference == ["/api/chat", "/api/embed"] * 2
        assert (await service.client.post("/ask", json={"question": "test"})).status_code == 200
        assert server.inference[-1] == "/api/chat"


@pytest.mark.asyncio
@pytest.mark.parametrize("fault", ["marker", "vector"])
async def test_invalid_warmup_stays_unready_until_valid_inference(fault: str) -> None:
    server = Server()
    server.fault = fault
    async with api(server) as service:

        async def failed() -> bool:
            response = await service.client.get("/ready")
            assert "PRIVATE_CANARY" not in response.text
            return response.json()["error_code"] == "VERIFICATION_FAILED"

        await eventually(failed)
        assert (await service.client.get("/health")).status_code == 200
        assert (await service.client.post("/ask", json={"question": "test"})).status_code == 503
        server.fault = None
        await eventually(lambda: ready(service.client))


@pytest.mark.asyncio
@pytest.mark.parametrize("model_index", [0, 1])
async def test_recovery_rejects_digest_changes_before_new_inference(model_index: int) -> None:
    server = Server()
    async with api(server) as service:
        await eventually(lambda: ready(service.client))
        selected = server.tags[model_index]
        original_digest = selected["digest"]
        selected["digest"] = "c" * 64
        server.loaded[selected["name"]] = selected["digest"]
        assert (await service.client.get("/ready")).status_code == 503

        async def rejected() -> bool:
            return (await service.client.get("/ready")).json()[
                "error_code"
            ] == "VERIFICATION_FAILED"

        await eventually(rejected)
        assert server.inference == ["/api/chat", "/api/embed"]
        selected["digest"] = original_digest
        server.loaded.clear()
        await eventually(lambda: ready(service.client))


@pytest.mark.asyncio
async def test_concurrent_readers_share_one_probe_and_reader_cancellation_is_isolated() -> None:
    server = Server()
    async with api(
        server, ollama_recovery_poll_seconds=60, ollama_recovery_max_backoff_seconds=60
    ) as service:
        await eventually(lambda: ready(service.client))
        before = server.paths.count("/api/ps")
        server.probe_entered.clear()
        server.probe_gate.clear()
        requests = [asyncio.create_task(service.client.get("/ready")) for _ in range(20)]
        await asyncio.wait_for(server.probe_entered.wait(), timeout=1)
        requests[0].cancel()
        with pytest.raises(asyncio.CancelledError):
            await requests[0]
        server.probe_gate.set()
        responses = await asyncio.gather(*requests[1:])
        assert all(response.status_code == 200 for response in responses)
        assert server.paths.count("/api/ps") - before == 1
        assert server.inference == ["/api/chat", "/api/embed"]


@pytest.mark.asyncio
@pytest.mark.parametrize("fault", ["remote", "missing", "duplicate", "digest"])
async def test_recovery_revalidates_local_inventory_before_dispatch(fault: str) -> None:
    server = Server()
    async with api(server) as service:
        await eventually(lambda: ready(service.client))
        original = [dict(row) for row in server.tags]
        if fault == "remote":
            server.tags[0]["remote_host"] = "https://untrusted.example"
        elif fault == "missing":
            server.tags.pop()
        elif fault == "duplicate":
            server.tags.append(dict(server.tags[0]))
        else:
            server.tags[0]["digest"] = "bad digest"
        server.loaded.clear()
        assert (await service.client.get("/ready")).status_code == 503

        async def rejected() -> bool:
            data = (await service.client.get("/ready")).json()
            return data["error_code"] in {"INVALID_INPUT", "VERIFICATION_FAILED"}

        await eventually(rejected)
        assert server.inference == ["/api/chat", "/api/embed"]
        server.tags[:] = original
        await eventually(lambda: ready(service.client))


@pytest.mark.asyncio
async def test_shutdown_cancels_warmup_without_late_embedding_or_retry() -> None:
    server = Server()
    server.inference_gate.clear()
    async with api(server) as service:
        await asyncio.wait_for(server.entered.wait(), timeout=1)
        assert (await service.client.get("/ready")).json()["recovery"] == {
            "retry_count": 0,
            "retry_in_progress": False,
            "next_retry_in_seconds": None,
        }
    assert server.cancelled.is_set()
    assert service.runtimes[0].report.status == "cancelled"
    assert server.inference == ["/api/chat"]
    before = len(server.paths)
    await asyncio.sleep(0.03)
    assert len(server.paths) == before


@pytest.mark.asyncio
async def test_shutdown_cancels_backoff_without_waiting_for_delay() -> None:
    server = Server()
    server.online = False
    async with asyncio.timeout(1):
        async with api(
            server, ollama_recovery_poll_seconds=60, ollama_recovery_max_backoff_seconds=60
        ) as service:

            async def failed() -> bool:
                return (await service.client.get("/ready")).json()["status"] == "failed"

            await eventually(failed)
    assert service.factory_calls == 1


@pytest.mark.asyncio
async def test_capped_backoff_resets_after_success_without_poll_driven_retries() -> None:
    server = Server()
    server.online = False
    config = Settings(
        ollama_embedding_dimensions=2,
        ollama_recovery_poll_seconds=5,
        ollama_recovery_max_backoff_seconds=20,
    )
    delays: asyncio.Queue[float] = asyncio.Queue()
    advance: asyncio.Queue[None] = asyncio.Queue()

    async def controlled_sleep(delay: float) -> None:
        delays.put_nowait(delay)
        await advance.get()

    async with httpx.AsyncClient(
        base_url="http://ollama.test", transport=httpx.MockTransport(server)
    ) as client:
        now = [100.0]
        recovery = OllamaRecovery(config, clock=lambda: now[0])
        task = asyncio.create_task(recovery.run(client, sleep=controlled_sleep))
        try:
            for index, expected in enumerate([5, 10, 20, 20], start=1):
                assert await asyncio.wait_for(delays.get(), timeout=1) == expected
                info = recovery.recovery_info()
                assert info == {
                    "retry_count": index - 1,
                    "retry_in_progress": False,
                    "next_retry_in_seconds": float(expected),
                }
                now[0] += 2
                assert recovery.recovery_info()["next_retry_in_seconds"] == expected - 2
                now[0] += 100
                assert recovery.recovery_info()["next_retry_in_seconds"] == 0
                before = len(server.paths)
                assert not any(await asyncio.gather(*(recovery.is_ready() for _ in range(20))))
                assert len(server.paths) == before == index
                if index == 4:
                    server.online = True
                advance.put_nowait(None)
            assert await asyncio.wait_for(delays.get(), timeout=1) == 5
            assert recovery.status == "ready" and recovery.error_code is None
            assert recovery.recovery_info() == {
                "retry_count": 0,
                "retry_in_progress": False,
                "next_retry_in_seconds": None,
            }
            server.online = False
            advance.put_nowait(None)
            assert await asyncio.wait_for(delays.get(), timeout=1) == 5
            assert recovery.status == "failed"
            assert recovery.recovery_info()["retry_count"] == 1
        finally:
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task
        assert recovery.status == "not_started"
        assert recovery.recovery_info() == {
            "retry_count": 0,
            "retry_in_progress": False,
            "next_retry_in_seconds": None,
        }


@pytest.mark.asyncio
async def test_hanging_factory_is_bounded_and_cancellation_keeps_liveness() -> None:
    config = Settings(ollama_warmup_total_seconds=0.1)
    cancelled = asyncio.Event()

    async def factory(client: httpx.AsyncClient, settings: Settings) -> OllamaReadiness:
        try:
            await asyncio.Event().wait()
        finally:
            cancelled.set()
        raise AssertionError("unreachable")

    app = create_app(config, runtime_factory=factory)
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://api.test"
        ) as client:

            async def timed_out() -> bool:
                return (await client.get("/ready")).json()["error_code"] == "TIMEOUT"

            await eventually(timed_out)
            assert cancelled.is_set()
            assert (await client.get("/health")).status_code == 200


@pytest.mark.asyncio
async def test_unexpected_factory_error_is_safe_and_recovery_can_continue() -> None:
    server = Server()
    config = Settings(ollama_embedding_dimensions=2, ollama_recovery_poll_seconds=0.01)
    attempts = 0
    async with httpx.AsyncClient(
        base_url="http://ollama.test", transport=httpx.MockTransport(server)
    ) as native:

        async def factory(client: httpx.AsyncClient, settings: Settings) -> OllamaReadiness:
            nonlocal attempts
            attempts += 1
            if attempts == 1:
                raise RuntimeError("PRIVATE_CANARY")
            return await configured_runtime(native, settings)

        app = create_app(config, runtime_factory=factory)
        async with app.router.lifespan_context(app):
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://api.test"
            ) as client:

                async def recovered() -> bool:
                    response = await client.get("/ready")
                    assert "PRIVATE_CANARY" not in response.text
                    return response.status_code == 200

                await eventually(recovered)
                assert attempts == 2
