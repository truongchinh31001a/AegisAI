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
        "OLLAMA_BASE_URL",
        "OLLAMA_RETRY",
    }
    for variable in tuple(os.environ):
        if variable.upper() in settings_variables:
            monkeypatch.delenv(variable)
    monkeypatch.chdir(tmp_path)
