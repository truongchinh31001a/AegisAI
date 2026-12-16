from pathlib import Path

import pytest
from pydantic import HttpUrl, ValidationError

from aegis.core.config import Settings


def test_settings_defaults() -> None:
    assert Settings().model_dump() == {
        "app_name": "aegis-ai",
        "app_version": "0.1.0",
        "app_env": "development",
        "log_level": "INFO",
        "api_host": "127.0.0.1",
        "api_port": 8000,
        "openai_api_key": None,
        "llm_provider": "ollama",
        "llm_model": "qwen2.5:7b-instruct",
        "ollama_base_url": HttpUrl("http://127.0.0.1:11434"),
        "ollama_retry": {"max_attempts": 3, "base_delay_seconds": 0.25, "max_delay_seconds": 2.0},
    }


def test_environment_overrides_application_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    overrides = {
        "APP_NAME": "aegis-test",
        "APP_VERSION": "0.2.0",
        "APP_ENV": "test",
        "LOG_LEVEL": "DEBUG",
        "API_HOST": "0.0.0.0",
        "API_PORT": "9000",
    }
    for variable, value in overrides.items():
        monkeypatch.setenv(variable, value)

    assert Settings().model_dump() == {
        **{variable.lower(): value for variable, value in overrides.items()},
        "api_port": 9000,
        "openai_api_key": None,
        "llm_provider": "ollama",
        "llm_model": "qwen2.5:7b-instruct",
        "ollama_base_url": HttpUrl("http://127.0.0.1:11434"),
        "ollama_retry": {"max_attempts": 3, "base_delay_seconds": 0.25, "max_delay_seconds": 2.0},
    }


def test_dotenv_loading_and_configuration_precedence(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / ".env").write_text("APP_NAME=from-dotenv\nAPI_PORT=9001\n", encoding="utf-8")
    assert Settings().app_name == "from-dotenv"
    assert Settings().api_port == 9001

    monkeypatch.setenv("API_PORT", "9002")
    assert Settings().api_port == 9002
    assert Settings(api_port=9003).api_port == 9003


@pytest.mark.parametrize(
    ("variable", "value", "field"),
    [
        ("APP_NAME", " ", "app_name"),
        ("APP_VERSION", "", "app_version"),
        ("APP_ENV", "invalid", "app_env"),
        ("LOG_LEVEL", "TRACE", "log_level"),
        ("API_HOST", "", "api_host"),
        ("API_HOST", "bad host", "api_host"),
        ("API_PORT", "0", "api_port"),
        ("API_PORT", "65536", "api_port"),
        ("API_PORT", "not-a-port", "api_port"),
        ("LLM_PROVIDER", "invalid", "llm_provider"),
        ("LLM_MODEL", "", "llm_model"),
    ],
)
def test_invalid_environment_is_rejected(
    monkeypatch: pytest.MonkeyPatch, variable: str, value: str, field: str
) -> None:
    monkeypatch.setenv(variable, value)
    with pytest.raises(ValidationError) as error:
        Settings()
    assert error.value.errors()[0]["loc"] == (field,)


@pytest.mark.parametrize("port", [1, 65535])
def test_valid_port_boundaries(port: int) -> None:
    assert Settings(api_port=port).api_port == port


def test_unknown_dotenv_key_is_rejected(tmp_path: Path) -> None:
    (tmp_path / ".env").write_text("APP_NAM=typo\n", encoding="utf-8")
    with pytest.raises(ValidationError) as error:
        Settings()
    assert error.value.errors()[0]["type"] == "extra_forbidden"


@pytest.mark.parametrize(
    "value",
    [
        '{"max_attempts":0}',
        '{"max_attempts":9}',
        '{"max_attempts":true}',
        '{"base_delay_seconds":3.0}',
    ],
)
def test_invalid_retry_environment_is_rejected(monkeypatch: pytest.MonkeyPatch, value: str) -> None:
    monkeypatch.setenv("OLLAMA_RETRY", value)
    with pytest.raises(ValidationError):
        Settings()


def test_optional_provider_secret_is_loaded_and_redacted(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    (tmp_path / ".env").write_text("OPENAI_API_KEY=synthetic-file-key\n", encoding="utf-8")
    from_file = Settings().openai_api_key
    assert from_file is not None
    assert from_file.get_secret_value() == "synthetic-file-key"
    monkeypatch.setenv("OPENAI_API_KEY", "synthetic-env-key")
    settings = Settings()
    assert settings.openai_api_key is not None
    assert settings.openai_api_key.get_secret_value() == "synthetic-env-key"
    assert "synthetic-env-key" not in repr(settings)
    assert "synthetic-env-key" not in settings.model_dump_json()
