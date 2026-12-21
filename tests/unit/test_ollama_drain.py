"""Admission, complete-operation leases and explicit shutdown failure semantics."""

import asyncio

import httpx
import pytest

from aegis.core.config import Settings
from aegis.core.embeddings import EmbeddingModel, EmbeddingRequest
from aegis.core.errors import OperationTimeoutError, ProviderUnavailableError
from aegis.core.llm import ModelMessage, ModelRequest
from apps.adapters.ollama_embeddings import ollama_embedding_provider
from apps.llm import llm_provider
from apps.ollama_drain import (
    DrainingEmbeddingProvider,
    DrainingLLMProvider,
    RequestDrain,
    drain_scope,
)


@pytest.mark.asyncio
async def test_drain_waits_for_existing_work_and_rejects_new_work_without_dispatch() -> None:
    gate = RequestDrain()
    entered = asyncio.Event()
    finish = asyncio.Event()

    async def work() -> int:
        entered.set()
        await finish.wait()
        return 7

    operation = asyncio.create_task(gate.run(work))
    await entered.wait()
    drain = asyncio.create_task(gate.drain())
    while gate.accepting:
        await asyncio.sleep(0)
    assert gate.active == 1 and not drain.done()
    invoked = False

    async def late() -> int:
        nonlocal invoked
        invoked = True
        return 0

    with pytest.raises(ProviderUnavailableError):
        await gate.run(late)
    assert not invoked
    finish.set()
    assert await operation == 7
    await drain
    assert gate.active == 0 and not gate.accepting
    await gate.drain()  # Repeated shutdown is safe, without reopening admission.


@pytest.mark.asyncio
async def test_deadline_does_not_cancel_work_or_claim_graceful_completion() -> None:
    gate = RequestDrain()
    entered = asyncio.Event()
    finish = asyncio.Event()

    async def work() -> None:
        entered.set()
        await finish.wait()

    operation = asyncio.create_task(gate.run(work))
    await entered.wait()
    with pytest.raises(OperationTimeoutError):
        await gate.drain(0.005)
    assert not operation.done() and gate.active == 1 and not gate.accepting
    await gate.abort()
    with pytest.raises(asyncio.CancelledError):
        await operation
    assert gate.active == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("outcome", ["cancel", "error"])
async def test_cancelled_and_failed_operations_release_leases(outcome: str) -> None:
    gate = RequestDrain()
    entered = asyncio.Event()
    finish = asyncio.Event()

    async def work() -> None:
        entered.set()
        await finish.wait()
        raise ProviderUnavailableError()

    operation = asyncio.create_task(gate.run(work))
    await entered.wait()
    if outcome == "cancel":
        operation.cancel()
        with pytest.raises(asyncio.CancelledError):
            await operation
    else:
        finish.set()
        with pytest.raises(ProviderUnavailableError):
            await operation
    await gate.drain()
    assert gate.active == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("timeout", [0.0, -1.0, 181.0, float("nan"), float("inf")])
async def test_invalid_shutdown_deadline_does_not_close_admission(timeout: float) -> None:
    gate = RequestDrain()
    with pytest.raises(ValueError):
        await gate.drain(timeout)
    assert gate.accepting


@pytest.mark.asyncio
async def test_ready_cannot_stay_true_if_admission_closed_while_checking_backend() -> None:
    gate = RequestDrain()
    entered = asyncio.Event()
    finish = asyncio.Event()

    async def backend() -> bool:
        entered.set()
        await finish.wait()
        return True

    checking = asyncio.create_task(gate.is_ready(backend))
    await entered.wait()
    await gate.drain()
    finish.set()
    assert await checking is False
    invoked = False

    async def forbidden() -> bool:
        nonlocal invoked
        invoked = True
        return True

    assert await gate.is_ready(forbidden) is False
    assert not invoked


@pytest.mark.asyncio
@pytest.mark.parametrize("timeout", [0.0, float("nan")])
async def test_bad_scope_deadline_is_rejected_before_body_dispatch(timeout: float) -> None:
    with pytest.raises(ValueError):
        async with drain_scope(timeout):
            raise AssertionError("Invalid configuration must not execute scope body")


@pytest.mark.asyncio
async def test_scope_deadline_aborts_owned_client_tasks_and_propagates_failure() -> None:
    entered = asyncio.Event()
    finish = asyncio.Event()

    async def work() -> None:
        entered.set()
        await finish.wait()

    operation: asyncio.Task[None]
    with pytest.raises(OperationTimeoutError):
        async with drain_scope(0.005) as gate:
            operation = asyncio.create_task(gate.run(work))
            await entered.wait()
    with pytest.raises(asyncio.CancelledError):
        await operation
    assert gate.active == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["generation", "embedding"])
async def test_composition_context_keeps_http_client_open_until_active_call_completes(
    monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    original = httpx.AsyncClient
    clients: list[httpx.AsyncClient] = []
    entered = asyncio.Event()
    finish = asyncio.Event()
    calls = 0

    async def server(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        entered.set()
        await finish.wait()
        if kind == "generation":
            return httpx.Response(
                200,
                json={
                    "model": "synthetic",
                    "done": True,
                    "done_reason": "stop",
                    "message": {"role": "assistant", "content": "OK"},
                },
            )
        return httpx.Response(200, json={"model": "synthetic", "embeddings": [[1.0, 0.0]]})

    def client(**kwargs: object) -> httpx.AsyncClient:
        instance = original(**kwargs, transport=httpx.MockTransport(server))
        clients.append(instance)
        return instance

    monkeypatch.setattr(httpx, "AsyncClient", client)
    model = EmbeddingModel(provider="ollama", name="synthetic", revision="offline", dimensions=2)
    context = (
        llm_provider(Settings())
        if kind == "generation"
        else ollama_embedding_provider(Settings(), model)
    )
    provider = await context.__aenter__()
    if isinstance(provider, DrainingLLMProvider):
        operation = asyncio.create_task(
            provider.generate(
                ModelRequest(
                    model="synthetic", messages=(ModelMessage(role="user", content="synthetic"),)
                )
            )
        )
    else:
        assert isinstance(provider, DrainingEmbeddingProvider)
        operation = asyncio.create_task(
            provider.embed(EmbeddingRequest(model=model, inputs=("synthetic",)))
        )
    await entered.wait()
    closing = asyncio.create_task(context.__aexit__(None, None, None))
    while provider.gate.accepting:
        await asyncio.sleep(0)
    assert not clients[0].is_closed and not closing.done()
    finish.set()
    await operation
    await closing
    assert clients[0].is_closed and calls == 1
