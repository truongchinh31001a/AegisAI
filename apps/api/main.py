"""HTTP composition root; the health endpoint reports application liveness only."""

from typing import Literal

from fastapi import FastAPI
from pydantic import BaseModel

from aegis.core.config import Settings


class HealthResponse(BaseModel):
    """Public liveness response, independent of any external service."""

    status: Literal["ok"] = "ok"
    service: str
    version: str


def create_app(settings: Settings | None = None) -> FastAPI:
    """Build an isolated application with injectable configuration."""
    config = settings if settings is not None else Settings()
    application = FastAPI(title=config.app_name, version=config.app_version)

    @application.get("/health", response_model=HealthResponse)
    def health() -> HealthResponse:
        return HealthResponse(service=config.app_name, version=config.app_version)

    return application


app = create_app()
