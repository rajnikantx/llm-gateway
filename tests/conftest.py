"""Shared pytest fixtures for LLM Gateway test suite."""

from __future__ import annotations

from collections.abc import AsyncIterator

import pytest
from httpx import ASGITransport, AsyncClient

from gateway.config import Settings
from gateway.main import create_app


@pytest.fixture
def test_settings() -> Settings:
    """Return isolated Settings instance for unit tests."""
    return Settings(
        app_env="test",
        deploy_profile="lite",
        log_level="WARNING",
        log_format="json",
    )


@pytest.fixture
async def client(test_settings: Settings) -> AsyncIterator[AsyncClient]:
    """Yield an async HTTP client wired to the FastAPI app lifespan."""
    app = create_app(test_settings)
    async with app.router.lifespan_context(app):
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://testserver") as async_client:
            yield async_client
