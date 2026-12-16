import json
import subprocess
import sys

import httpx
import pytest
from pydantic import ValidationError

from aegis.core.config import Settings
from aegis.core.errors import InvalidInputError, ProviderUnavailableError
from aegis.core.llm import ModelMessage, ModelRequest, ModelResponse
from aegis.llm.fake import FakeCompletion, FakeLLMProvider
from apps import llm


@pytest.mark.asyncio
async def test_ollama_context_is_selected_by_default_and_owns_its_client(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    original = httpx.AsyncClient
    clients: list[httpx.AsyncClient] = []

    def create_client(**kwargs: object) -> httpx.AsyncClient:
        assert kwargs["trust_env"] is False
        assert kwargs["follow_redirects"] is False
        client = original(**kwargs)
        clients.append(client)
        return client

    monkeypatch.setattr("apps.adapters.ollama.httpx.AsyncClient", create_client)
    async with llm.llm_provider(Settings()) as provider:
        assert type(provider).__name__ == "OllamaProvider"
        assert not clients[0].is_closed
    assert clients[0].is_closed


@pytest.mark.asyncio
async def test_fake_selection_requires_an_explicit_script() -> None:
    settings = Settings(llm_provider="fake")
    async with llm.llm_provider(
        settings, fake_script=[FakeCompletion(text="synthetic")]
    ) as provider:
        assert isinstance(provider, FakeLLMProvider)
    with pytest.raises(InvalidInputError):
        async with llm.llm_provider(settings):
            raise AssertionError("Missing fake script should not select another backend")


@pytest.mark.asyncio
async def test_invalid_provider_does_not_fall_back_to_cloud() -> None:
    with pytest.raises(InvalidInputError):
        async with llm.llm_provider(Settings.model_construct(llm_provider="invalid")):
            raise AssertionError("No provider should be created")


@pytest.mark.parametrize(
    "value",
    [
        "ftp://localhost:11434",
        "http://user:secret@localhost:11434",
        "http://localhost:11434/api",
        "http://localhost:11434?q=x",
    ],
)
def test_ollama_configuration_requires_an_http_origin(value: str) -> None:
    with pytest.raises(ValidationError):
        Settings(ollama_base_url=value)


def test_environment_overrides_local_backend_and_model(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LLM_PROVIDER", "ollama")
    monkeypatch.setenv("LLM_MODEL", "synthetic-model:1b")
    monkeypatch.setenv("OLLAMA_BASE_URL", "http://localhost:11435")
    settings = Settings()
    assert settings.llm_model == "synthetic-model:1b"
    assert str(settings.ollama_base_url) == "http://localhost:11435/"


def test_cli_uses_configured_local_model_without_requiring_a_cloud_key(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    recorded: list[tuple[Settings, ModelRequest]] = []

    async def generate(settings: Settings, request: ModelRequest) -> ModelResponse:
        recorded.append((settings, request))
        return await FakeLLMProvider([FakeCompletion(text="Kết quả tổng hợp")]).generate(request)

    monkeypatch.setattr(llm, "generate", generate)
    monkeypatch.setattr(sys, "argv", ["apps.llm", "--prompt", "synthetic prompt"])
    llm.main()
    settings, request = recorded[0]
    assert settings.llm_provider == "ollama"
    assert settings.openai_api_key is None
    assert request.model == "qwen2.5:7b-instruct"
    assert request.messages == (ModelMessage(role="user", content="synthetic prompt"),)
    output = capsys.readouterr().out
    assert output.isascii()
    assert json.loads(output)["messages"][0]["content"] == "Kết quả tổng hợp"


def test_cli_failure_prints_safe_error_and_exits_nonzero(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    async def generate(settings: Settings, request: ModelRequest) -> ModelResponse:
        raise ProviderUnavailableError()

    monkeypatch.setattr(llm, "generate", generate)
    monkeypatch.setattr(sys, "argv", ["apps.llm", "--prompt", "synthetic prompt"])
    with pytest.raises(SystemExit) as exit_status:
        llm.main()
    assert exit_status.value.code == 1
    assert json.loads(capsys.readouterr().err)["error"]["code"] == "PROVIDER_UNAVAILABLE"


def test_local_composition_can_import_without_openai_installed() -> None:
    source = """
import importlib.abc
import sys
class BlockCloudSDK(importlib.abc.MetaPathFinder):
    def find_spec(self, fullname, path=None, target=None):
        if fullname == "openai" or fullname.startswith("openai."):
            raise ImportError("OpenAI SDK unavailable in this simulated local-only install")
sys.meta_path.insert(0, BlockCloudSDK())
import asyncio
from apps.llm import llm_provider
from aegis.core.config import Settings
assert Settings().llm_provider == "ollama"
async def main():
    async with llm_provider(Settings()) as provider:
        assert type(provider).__name__ == "OllamaProvider"
asyncio.run(main())
assert "openai" not in sys.modules
"""
    result = subprocess.run(
        [sys.executable, "-c", source], capture_output=True, text=True, timeout=10
    )
    assert result.returncode == 0, result.stderr
