"""P1-07: configuration errors stop before client allocation or provider dispatch."""

import json
import sys
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import pytest

from aegis.core.config import Settings
from aegis.core.errors import InvalidInputError
from aegis.core.llm import LLMProvider, ModelRequest, ModelResponse
from apps import llm


@pytest.mark.parametrize(
    "arguments",
    [
        ["--model", ""],
        ["--model", " "],
        ["--model", "bad model"],
        ["--timeout", "nan"],
        ["--timeout", "inf"],
        ["--timeout", "0"],
        ["--max-output-tokens", "15"],
    ],
)
def test_invalid_cli_bounds_or_explicit_model_never_dispatch(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    arguments: list[str],
) -> None:
    async def forbidden(settings: Settings, request: ModelRequest) -> ModelResponse:
        raise AssertionError("Invalid configuration must not dispatch")

    monkeypatch.setattr(llm, "generate", forbidden)
    monkeypatch.setattr(
        sys, "argv", ["apps.llm", "--prompt", "SYNTHETIC_PRIVATE_CANARY", *arguments]
    )
    with pytest.raises(SystemExit) as caught:
        llm.main()
    assert caught.value.code == 1
    output = capsys.readouterr()
    assert output.out == ""
    assert json.loads(output.err)["error"]["code"] == "INVALID_INPUT"
    assert "SYNTHETIC_PRIVATE_CANARY" not in output.err


@pytest.mark.parametrize(
    "setting,value",
    [
        ("OLLAMA_RETRY", '{"max_attempts": SYNTHETIC_PRIVATE_CANARY}'),
        ("OLLAMA_RETRY", "not-json"),
        ("OLLAMA_RETRY", "[]"),
        ("LLM_MODEL", ""),
        ("LLM_PROVIDER", "unknown"),
    ],
)
def test_bad_environment_is_safe_json_before_dispatch(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    setting: str,
    value: str,
) -> None:
    async def forbidden(settings: Settings, request: ModelRequest) -> ModelResponse:
        raise AssertionError("Invalid settings must not dispatch")

    monkeypatch.setenv(setting, value)
    monkeypatch.setattr(llm, "generate", forbidden)
    monkeypatch.setattr(sys, "argv", ["apps.llm", "--prompt", "synthetic"])
    with pytest.raises(SystemExit) as caught:
        llm.main()
    assert caught.value.code == 1
    output = capsys.readouterr()
    assert output.out == ""
    assert json.loads(output.err)["error"] == InvalidInputError().to_dict()
    assert "SYNTHETIC_PRIVATE_CANARY" not in output.err
    assert "Traceback" not in output.err


@pytest.mark.asyncio
async def test_explicit_cloud_selection_without_sdk_never_falls_back(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    @asynccontextmanager
    async def forbidden(settings: Settings) -> AsyncIterator[LLMProvider]:
        raise AssertionError("Missing SDK must not fall back to another provider")
        yield  # Only makes this a context manager; entering it already fails the test.

    monkeypatch.setitem(sys.modules, "apps.adapters.openai", None)
    monkeypatch.setattr(llm, "ollama_provider", forbidden)
    with pytest.raises(InvalidInputError) as caught:
        async with llm.llm_provider(Settings(llm_provider="openai")):
            raise AssertionError("No provider may be yielded")
    assert caught.value.to_dict() == InvalidInputError().to_dict()
    assert caught.value.__cause__ is None
