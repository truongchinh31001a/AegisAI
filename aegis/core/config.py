"""Validated application configuration without application-framework dependencies."""

from typing import Literal, Self

from pydantic import Field, HttpUrl, SecretStr, field_validator, model_validator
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
    llm_provider: Literal["ollama", "vllm", "fake", "openai"] = "ollama"
    llm_model: Identifier = "qwen3:4b-instruct-2507-q4_K_M"
    ollama_context_tokens: int = Field(default=8192, ge=1024, le=262144)
    ollama_embedding_model: Identifier = "qwen3-embedding:0.6b"
    ollama_embedding_dimensions: int = Field(default=1024, ge=1, le=4096)
    ollama_warmup_timeout_seconds: float = Field(default=180.0, gt=0, le=180)
    ollama_warmup_total_seconds: float = Field(default=300.0, gt=0, le=360)
    ollama_recovery_poll_seconds: float = Field(default=5.0, gt=0, le=60)
    ollama_recovery_max_backoff_seconds: float = Field(default=60.0, gt=0, le=300)
    ollama_drain_timeout_seconds: float = Field(default=30.0, gt=0, le=180)
    ollama_base_url: HttpUrl = HttpUrl("http://127.0.0.1:11434")
    ollama_retry: RetryPolicy = Field(default_factory=RetryPolicy)
    vllm_base_url: HttpUrl = HttpUrl("http://127.0.0.1:18080")
    vllm_api_key: SecretStr | None = Field(default=None, repr=False)

    @model_validator(mode="after")
    def recovery_intervals(self) -> Self:
        if self.ollama_recovery_max_backoff_seconds < self.ollama_recovery_poll_seconds:
            raise ValueError("Recovery backoff cap must not be smaller than the poll interval")
        return self

    @field_validator("vllm_base_url")
    @classmethod
    def vllm_local_origin(cls, value: HttpUrl) -> HttpUrl:
        if (
            value.host not in {"127.0.0.1", "localhost", "::1"}
            or value.scheme != "http"
            or value.username is not None
            or value.password is not None
            or value.path not in {None, "/"}
            or value.query is not None
            or value.fragment is not None
        ):
            raise ValueError("VLLM_BASE_URL must be a loopback HTTP origin")
        return value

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
