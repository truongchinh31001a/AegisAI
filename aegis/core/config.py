"""Validated application configuration without application-framework dependencies."""

from typing import Literal

from pydantic import Field, HttpUrl, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from aegis.core.contracts import Identifier
from aegis.core.llm import RetryPolicy


class Settings(BaseSettings):
    """Load settings from constructor values, environment variables, then .env."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="forbid",
        str_strip_whitespace=True,
        frozen=True,
    )

    app_name: str = Field(default="aegis-ai", min_length=1)
    app_version: str = Field(default="0.1.0", min_length=1)
    app_env: Literal["development", "test", "staging", "production"] = "development"
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"] = "INFO"
    api_host: str = Field(default="127.0.0.1", min_length=1, pattern=r"^\S+$")
    api_port: int = Field(default=8000, ge=1, le=65535)
    openai_api_key: SecretStr | None = Field(default=None, repr=False)
    llm_provider: Literal["ollama", "fake", "openai"] = "ollama"
    llm_model: Identifier = "qwen2.5:7b-instruct"
    ollama_base_url: HttpUrl = HttpUrl("http://127.0.0.1:11434")
    ollama_retry: RetryPolicy = Field(default_factory=RetryPolicy)

    @field_validator("ollama_base_url")
    @classmethod
    def ollama_origin_only(cls, value: HttpUrl) -> HttpUrl:
        if (
            value.username is not None
            or value.password is not None
            or value.query is not None
            or value.fragment is not None
            or value.path not in {None, "/"}
        ):
            raise ValueError(
                "OLLAMA_BASE_URL must be an HTTP(S) origin without credentials or path"
            )
        return value
