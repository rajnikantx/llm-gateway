"""Phase 0 foundation tests: config, health probes, request IDs, and error envelopes."""

from __future__ import annotations

from unittest.mock import AsyncMock

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from pydantic import BaseModel

from gateway import __version__
from gateway.api.errors import AuthenticationError, BudgetExceededError, RateLimitError
from gateway.config import Settings, normalize_async_database_url
from gateway.main import create_app


class _EchoPayload(BaseModel):
    model: str


def test_database_url_normalization() -> None:
    assert (
        normalize_async_database_url("postgres://user:pass@host:5432/db")
        == "postgresql+asyncpg://user:pass@host:5432/db"
    )
    assert (
        normalize_async_database_url("postgresql://user:pass@host:5432/db")
        == "postgresql+asyncpg://user:pass@host:5432/db"
    )
    assert (
        normalize_async_database_url("postgresql+asyncpg://user:pass@host:5432/db")
        == "postgresql+asyncpg://user:pass@host:5432/db"
    )


def test_deploy_profile_defaults(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CORS_ALLOW_ORIGINS", "https://ui.example.com, http://localhost:5173")
    lite = Settings(deploy_profile="lite")
    assert lite.cors_allow_origins == ["https://ui.example.com", "http://localhost:5173"]
    assert lite.enable_onnx_injection is False
    assert lite.enable_presidio_pii is False
    assert lite.enable_local_embedder is False
    assert lite.ml_workers == 0

    full = Settings(deploy_profile="full")
    assert full.enable_onnx_injection is True
    assert full.enable_presidio_pii is True
    assert full.enable_local_embedder is True
    assert full.ml_workers == 2


async def test_health_live_returns_ok_and_request_id(client: AsyncClient) -> None:
    response = await client.get("/health/live")
    assert response.status_code == 200
    body = response.json()
    assert body == {
        "status": "ok",
        "service": "llm-gateway",
        "version": __version__,
        "profile": "lite",
    }
    assert response.headers["X-Gateway-Request-ID"].startswith("req_")


async def test_health_live_preserves_caller_request_id(client: AsyncClient) -> None:
    response = await client.get("/health/live", headers={"X-Gateway-Request-ID": "req_custom_123"})
    assert response.status_code == 200
    assert response.headers["X-Gateway-Request-ID"] == "req_custom_123"


async def test_health_ready_ok_when_dependencies_up(test_settings: Settings) -> None:
    app = create_app(test_settings)
    async with app.router.lifespan_context(app):
        app.state.db.ping = AsyncMock(return_value=(True, None))
        app.state.redis.ping = AsyncMock(return_value=(True, None))

        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
            resp = await ac.get("/health/ready")

    assert resp.status_code == 200
    data = resp.json()
    assert data["status"] == "ready"
    assert data["dependencies"]["postgres"]["status"] == "up"
    assert data["dependencies"]["redis"]["status"] == "up"


async def test_health_ready_degraded_returns_503(test_settings: Settings) -> None:
    app = create_app(test_settings)
    async with app.router.lifespan_context(app):
        app.state.db.ping = AsyncMock(return_value=(True, None))
        app.state.redis.ping = AsyncMock(return_value=(False, "connection refused"))

        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
            resp = await ac.get("/health/ready")

    assert resp.status_code == 503
    data = resp.json()
    assert data["status"] == "degraded"
    assert data["dependencies"]["postgres"]["status"] == "up"
    assert data["dependencies"]["redis"]["status"] == "down"
    assert "connection refused" in data["dependencies"]["redis"]["error"]


async def test_openai_error_envelopes(test_settings: Settings) -> None:
    app: FastAPI = create_app(test_settings)

    @app.get("/_test/auth-fail")
    async def _auth_fail() -> None:
        raise AuthenticationError()

    @app.get("/_test/rate-limit")
    async def _rate_limit() -> None:
        raise RateLimitError("RPM exceeded", retry_after_seconds=12)

    @app.get("/_test/budget")
    async def _budget() -> None:
        raise BudgetExceededError()

    @app.post("/_test/validate")
    async def _validate(payload: _EchoPayload) -> dict[str, str]:
        return {"model": payload.model}

    async with (
        app.router.lifespan_context(app),
        AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac,
    ):
        r_auth = await ac.get("/_test/auth-fail")
        assert r_auth.status_code == 401
        assert r_auth.json()["error"]["type"] == "authentication_error"
        assert r_auth.json()["error"]["code"] == "invalid_api_key"
        assert "X-Gateway-Request-ID" in r_auth.headers

        r_rl = await ac.get("/_test/rate-limit")
        assert r_rl.status_code == 429
        assert r_rl.headers["Retry-After"] == "12"
        assert r_rl.json()["error"]["code"] == "rate_limit_exceeded"

        r_budget = await ac.get("/_test/budget")
        assert r_budget.status_code == 429
        assert r_budget.json()["error"]["code"] == "budget_exceeded"

        r_val = await ac.post("/_test/validate", json={})
        assert r_val.status_code == 422
        assert r_val.json()["error"]["code"] == "validation_error"
        assert r_val.json()["error"]["param"] == "body.model"

        r_404 = await ac.get("/does-not-exist")
        assert r_404.status_code == 404
        assert r_404.json()["error"]["code"] == "http_404"
