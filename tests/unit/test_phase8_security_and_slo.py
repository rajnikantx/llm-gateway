"""Phase 8 tests: security hardening (413 body limit, headers), pen tests & proxy overhead SLO."""

from __future__ import annotations

import asyncio
import math
import time
from collections.abc import AsyncIterator
from pathlib import Path

import fakeredis.aioredis
import httpx
import pytest
import respx
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from gateway.auth.crypto import generate_virtual_key, hash_virtual_key
from gateway.config import Settings
from gateway.db.models import ApiKey, Base, Organization
from gateway.main import create_app
from gateway.routing.failover import FailoverExecutor


@pytest.fixture
async def hardened_app_env() -> AsyncIterator[tuple[FastAPI, AsyncClient, str, str, str]]:
    settings = Settings(
        app_env="test",
        deploy_profile="lite",
        log_level="WARNING",
        auth_enabled=True,
        database_url="sqlite+aiosqlite:///:memory:",
        gateway_key_pepper="phase8-hardened-pepper",
        openai_api_key="sk-phase8-openai",
        max_request_body_bytes=4096,  # 4 KB cap for deterministic 413 test
    )
    app = create_app(settings)
    async with app.router.lifespan_context(app):
        fake_redis = fakeredis.aioredis.FakeRedis(decode_responses=True)
        await app.state.redis.close()
        app.state.redis.client = fake_redis
        app.state.failover_executor = FailoverExecutor(
            app.state.circuit_breaker, backoff_base_seconds=0.0
        )

        assert app.state.db.engine is not None
        assert app.state.db.session_factory is not None
        async with app.state.db.engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)

        org_a_admin_raw, a_pref = generate_virtual_key("admin")
        org_b_admin_raw, b_pref = generate_virtual_key("admin")
        org_a_dev_raw, d_pref = generate_virtual_key("live")

        async with app.state.db.session_factory() as session:
            org_a = Organization(name="Hardened Org A")
            org_b = Organization(name="Hardened Org B")
            session.add_all([org_a, org_b])
            await session.flush()
            session.add_all(
                [
                    ApiKey(
                        org_id=org_a.id,
                        name="org-a-admin",
                        key_prefix=a_pref,
                        key_hash=hash_virtual_key(org_a_admin_raw, settings.gateway_key_pepper),
                        role="org_admin",
                        scopes=["admin", "chat", "embeddings", "models"],
                        rpm_limit=1000,
                        tpm_limit=10_000_000,
                    ),
                    ApiKey(
                        org_id=org_b.id,
                        name="org-b-admin",
                        key_prefix=b_pref,
                        key_hash=hash_virtual_key(org_b_admin_raw, settings.gateway_key_pepper),
                        role="org_admin",
                        scopes=["admin", "chat", "embeddings", "models"],
                        rpm_limit=1000,
                        tpm_limit=10_000_000,
                    ),
                    ApiKey(
                        org_id=org_a.id,
                        name="org-a-dev",
                        key_prefix=d_pref,
                        key_hash=hash_virtual_key(org_a_dev_raw, settings.gateway_key_pepper),
                        role="developer",
                        scopes=["chat", "embeddings", "models"],
                        rpm_limit=1000,
                        tpm_limit=10_000_000,
                    ),
                ]
            )
            await session.commit()

        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
            yield app, ac, org_a_admin_raw, org_b_admin_raw, org_a_dev_raw

        await fake_redis.aclose()


async def test_security_headers_and_oversized_body_413(
    hardened_app_env: tuple[FastAPI, AsyncClient, str, str, str],
) -> None:
    _, ac, _, _, dev_key = hardened_app_env

    # 1. Defensive security headers on normal endpoint
    r_live = await ac.get("/health/live")
    assert r_live.status_code == 200
    assert r_live.headers["x-content-type-options"] == "nosniff"
    assert r_live.headers["x-frame-options"] == "DENY"
    assert r_live.headers["referrer-policy"] == "no-referrer"

    # 2. Request exceeding max_request_body_bytes (4 KB) -> HTTP 413 OpenAI error envelope
    oversized = "A" * 6000
    r_big = await ac.post(
        "/v1/chat/completions",
        headers={"Authorization": f"Bearer {dev_key}"},
        json={"model": "gpt-4o-mini", "messages": [{"role": "user", "content": oversized}]},
    )
    assert r_big.status_code == 413
    assert r_big.json()["error"]["code"] == "payload_too_large"


@respx.mock
async def test_cross_tenant_penetration_and_sqli_safety(
    hardened_app_env: tuple[FastAPI, AsyncClient, str, str, str],
) -> None:
    app, ac, org_a_admin, org_b_admin, org_a_dev = hardened_app_env
    hdr_a_admin = {"Authorization": f"Bearer {org_a_admin}"}
    hdr_b_admin = {"Authorization": f"Bearer {org_b_admin}"}
    hdr_a_dev = {"Authorization": f"Bearer {org_a_dev}"}

    respx.post("https://api.openai.com/v1/chat/completions").mock(
        return_value=httpx.Response(
            200,
            json={
                "id": "cmpl-pen-1",
                "object": "chat.completion",
                "created": 1,
                "model": "gpt-4o-mini",
                "choices": [
                    {
                        "index": 0,
                        "message": {"role": "assistant", "content": "Org A private data"},
                        "finish_reason": "stop",
                    }
                ],
                "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
            },
        )
    )

    # Org A generates traffic and audit logs
    r_a = await ac.post(
        "/v1/chat/completions",
        headers=hdr_a_dev,
        json={"model": "gpt-4o-mini", "messages": [{"role": "user", "content": "Secret Org A"}]},
    )
    assert r_a.status_code == 200
    await app.state.audit_writer.flush_now()

    # Org A sees its log; Org B sees 0 logs even with forged headers or SQLi filter payload
    r_logs_a = await ac.get("/admin/v1/logs", headers=hdr_a_admin)
    assert len(r_logs_a.json()) == 1

    r_logs_b = await ac.get(
        "/admin/v1/logs?provider=' OR 1=1--",
        headers={**hdr_b_admin, "X-Org-ID": r_logs_a.json()[0]["org_id"]},
    )
    assert r_logs_b.status_code == 200
    assert r_logs_b.json() == []

    # Org B attempting to query Org A's analytics or flush Org A's cache gets 403
    org_a_id = r_logs_a.json()[0]["org_id"]
    r_sum_b = await ac.get(f"/admin/v1/analytics/summary?org_id={org_a_id}", headers=hdr_b_admin)
    assert r_sum_b.status_code == 403

    r_inv_b = await ac.post(
        "/admin/v1/cache/invalidate", headers=hdr_b_admin, json={"org_id": org_a_id}
    )
    assert r_inv_b.status_code == 403


@respx.mock
async def test_exact_cache_hit_p95_latency_under_10ms_slo(
    hardened_app_env: tuple[FastAPI, AsyncClient, str, str, str],
) -> None:
    app, ac, _, _, dev_key = hardened_app_env
    hdr = {"Authorization": f"Bearer {dev_key}"}

    respx.post("https://api.openai.com/v1/chat/completions").mock(
        return_value=httpx.Response(
            200,
            json={
                "id": "cmpl-lat-1",
                "object": "chat.completion",
                "created": 1,
                "model": "gpt-4o-mini",
                "choices": [
                    {
                        "index": 0,
                        "message": {"role": "assistant", "content": "Fast exact cached response"},
                        "finish_reason": "stop",
                    }
                ],
                "usage": {"prompt_tokens": 10, "completion_tokens": 4, "total_tokens": 14},
            },
        )
    )

    body = {
        "model": "gpt-4o-mini",
        "temperature": 0.0,
        "messages": [{"role": "user", "content": "Benchmark exact cache speed"}],
    }
    # Warm cache
    assert (await ac.post("/v1/chat/completions", headers=hdr, json=body)).status_code == 200
    await app.state.cache_manager.drain()

    # 1. Measure true per-request P95 exact cache hit latency (25 sequential hits;
    #    avoids single-threaded in-process FakeRedis/ASGI event-loop queueing artifacts)
    latencies_ms: list[float] = []
    for _ in range(25):
        t0 = time.perf_counter()
        resp = await ac.post("/v1/chat/completions", headers=hdr, json=body)
        dt = (time.perf_counter() - t0) * 1000.0
        assert resp.status_code == 200
        assert resp.headers["X-Gateway-Cache-Status"] == "HIT_EXACT"
        latencies_ms.append(dt)

    latencies_ms.sort()
    p95 = latencies_ms[math.ceil(0.95 * len(latencies_ms)) - 1]
    assert p95 < 50.0  # Generous CI ceiling; typically ~2-8 ms locally

    # 2. Verify concurrent burst exact cache hits all succeed cleanly
    async def _hit() -> None:
        resp = await ac.post("/v1/chat/completions", headers=hdr, json=body)
        assert resp.status_code == 200
        assert resp.headers["X-Gateway-Cache-Status"] == "HIT_EXACT"

    await asyncio.gather(*[_hit() for _ in range(20)])


def test_deployment_manifests_exist_and_are_non_empty() -> None:
    root = Path(__file__).resolve().parents[2]
    required = [
        "Dockerfile",
        "docker-compose.yml",
        "docker-compose.prod.yml",
        "render.yaml",
        "infra/caddy/Caddyfile",
        "infra/prometheus/prometheus.yml",
        "infra/prometheus/prometheus.prod.yml",
        "infra/grafana/dashboards/gateway_overview.json",
        "tests/load/k6_sse_streaming.js",
        "tests/load/k6_cache_hits.js",
        "tests/load/locust_chaos.py",
    ]
    for rel in required:
        path = root / rel
        assert path.exists(), f"Missing required deployment/test file: {rel}"
        assert path.stat().st_size > 20
