"""Offline upstream fixture over a real local proxy socket, never live Ollama evidence."""

import asyncio
import json
from collections.abc import Iterator

import httpx
import pytest

from aegis.core.embeddings import EmbeddingModel, EmbeddingRequest
from aegis.core.errors import VerificationFailedError
from aegis.core.llm import ModelMessage, ModelRequest
from apps.adapters.ollama import OllamaProvider
from apps.adapters.ollama_embeddings import OllamaEmbeddingProvider
from apps.adapters.vllm import VLLMProvider
from apps.ollama_r1_technical import FAULTS, FaultProxy


@pytest.fixture
def proxy(monkeypatch: pytest.MonkeyPatch) -> Iterator[FaultProxy]:
    original = httpx.Client

    def upstream(request: httpx.Request) -> httpx.Response:
        assert request.url.host == "127.0.0.1"
        body = json.loads(request.content)
        if request.url.path == "/v1/chat/completions":
            assert request.headers["Authorization"] == "Bearer synthetic-unit-key"
            return httpx.Response(
                200,
                json={
                    "model": body["model"],
                    "choices": [
                        {
                            "index": 0,
                            "finish_reason": "stop",
                            "message": {"role": "assistant", "content": "OK"},
                        }
                    ],
                },
            )
        if request.url.path == "/api/chat":
            return httpx.Response(
                200,
                json={
                    "model": body["model"],
                    "done": True,
                    "done_reason": "stop",
                    "message": {"role": "assistant", "content": "OK"},
                    "prompt_eval_count": 10,
                    "eval_count": 1,
                },
            )
        return httpx.Response(
            200,
            json={
                "model": body["model"],
                "embeddings": [[1.0, 0.0], [0.0, 1.0]],
                "prompt_eval_count": 12,
            },
        )

    def client(**kwargs: object) -> httpx.Client:
        return original(**kwargs, transport=httpx.MockTransport(upstream))

    monkeypatch.setattr("apps.ollama_r1_technical.httpx.Client", client)
    service = FaultProxy("http://127.0.0.1:12345")
    service.start()
    try:
        yield service
    finally:
        service.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", FAULTS)
async def test_faults_reach_native_adapter_and_recovery_is_not_false_rejection(
    proxy: FaultProxy, mode: str
) -> None:
    model = EmbeddingModel(provider="ollama", name="synthetic:v1", revision="fixture", dimensions=2)
    request = EmbeddingRequest(model=model, inputs=("synthetic one", "synthetic two"))
    async with httpx.AsyncClient(base_url=proxy.base_url, trust_env=False) as client:
        adapter = OllamaEmbeddingProvider(client, model)
        assert len((await adapter.embed(request)).vectors) == 2
        proxy.mode = mode
        with pytest.raises(VerificationFailedError):
            if mode == "chat_json":
                await OllamaProvider(client).generate(
                    ModelRequest(
                        model=model.name,
                        messages=(ModelMessage(role="user", content="Synthetic fixture"),),
                    )
                )
            else:
                await adapter.embed(request)
        record = proxy.ledger[-1]
        assert record["mode"] == mode and record["upstream_status"] == 200
        assert record["upstream_sha256"] != record["downstream_sha256"]
        proxy.mode = "pass"
        response = await adapter.embed(request)
        assert response.model == model and len(response.vectors) == 2
        assert len(proxy.ledger) == 3
    await asyncio.sleep(0)


@pytest.mark.parametrize(
    "url",
    [
        "http://192.0.2.1",
        "https://127.0.0.1",
        "http://user:secret@127.0.0.1",
        "http://127.0.0.1/path",
        "http://127.0.0.1?token=secret",
    ],
)
def test_fault_proxy_rejects_unowned_origins_and_credentials(url: str) -> None:
    with pytest.raises(ValueError):
        FaultProxy(url)


@pytest.mark.asyncio
async def test_chat_completions_proxy_forwards_auth_without_recording_it(proxy: FaultProxy) -> None:
    proxy.paths = {"/v1/chat/completions"}
    proxy.headers = {"Authorization": "Bearer synthetic-unit-key"}
    request = ModelRequest(
        model="synthetic", messages=(ModelMessage(role="user", content="synthetic"),)
    )
    async with httpx.AsyncClient(base_url=proxy.base_url, trust_env=False) as client:
        provider = VLLMProvider(client)
        assert (await provider.generate(request)).messages[0].content == "OK"
        proxy.mode = "chat_json"
        with pytest.raises(VerificationFailedError):
            await provider.generate(request)
        proxy.mode = "pass"
        assert (await provider.generate(request)).messages[0].content == "OK"
    assert len(proxy.ledger) == 3
    assert "synthetic-unit-key" not in json.dumps(proxy.ledger)
