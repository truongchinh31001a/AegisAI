import pytest
from httpx import ASGITransport, AsyncClient
from pydantic import ValidationError

from aegis.core.config import Settings


@pytest.mark.asyncio
async def test_health_status_and_response_contract() -> None:
    from apps.api.main import create_app

    transport = ASGITransport(app=create_app(Settings()))
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.get("/health")

    assert response.status_code == 200
    assert response.headers["content-type"] == "application/json"
    assert response.json() == {"status": "ok", "service": "aegis-ai", "version": "0.1.0"}


@pytest.mark.asyncio
async def test_health_uses_injected_settings_and_keeps_apps_isolated() -> None:
    from apps.api.main import create_app

    custom_app = create_app(Settings(app_name="custom-aegis", app_version="0.2.0"))
    async with (
        AsyncClient(
            transport=ASGITransport(app=custom_app), base_url="http://test"
        ) as custom_client,
        AsyncClient(
            transport=ASGITransport(app=create_app()), base_url="http://test"
        ) as default_client,
    ):
        assert (await custom_client.get("/health")).json() == {
            "status": "ok",
            "service": "custom-aegis",
            "version": "0.2.0",
        }
        assert (await default_client.get("/health")).json()["version"] == "0.1.0"
    assert custom_app.version == "0.2.0"


@pytest.mark.asyncio
async def test_factory_loads_environment_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    from apps.api.main import create_app

    monkeypatch.setenv("APP_VERSION", "0.3.0")
    async with AsyncClient(
        transport=ASGITransport(app=create_app()), base_url="http://test"
    ) as client:
        assert (await client.get("/health")).json()["version"] == "0.3.0"


def test_factory_rejects_invalid_configuration(monkeypatch: pytest.MonkeyPatch) -> None:
    from apps.api.main import create_app

    monkeypatch.setenv("API_PORT", "0")
    with pytest.raises(ValidationError):
        create_app()
