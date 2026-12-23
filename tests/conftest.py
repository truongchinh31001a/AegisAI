"""Keep tests independent of the developer's environment and local .env file."""

import os
from pathlib import Path

import pytest


@pytest.fixture(autouse=True)
def isolated_settings_environment(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    settings_variables = {
        "APP_NAME",
        "APP_VERSION",
        "APP_ENV",
        "LOG_LEVEL",
        "API_HOST",
        "API_PORT",
        "OPENAI_API_KEY",
        "LLM_PROVIDER",
        "LLM_MODEL",
        "OLLAMA_CONTEXT_TOKENS",
        "OLLAMA_BASE_URL",
        "OLLAMA_RETRY",
        "OLLAMA_EMBEDDING_MODEL",
        "OLLAMA_EMBEDDING_DIMENSIONS",
        "OLLAMA_WARMUP_TIMEOUT_SECONDS",
        "OLLAMA_WARMUP_TOTAL_SECONDS",
        "OLLAMA_RECOVERY_POLL_SECONDS",
        "OLLAMA_RECOVERY_MAX_BACKOFF_SECONDS",
        "OLLAMA_DRAIN_TIMEOUT_SECONDS",
        "VLLM_BASE_URL",
        "VLLM_API_KEY",
    }
    for variable in tuple(os.environ):
        if variable.upper() in settings_variables:
            monkeypatch.delenv(variable)
    monkeypatch.chdir(tmp_path)
