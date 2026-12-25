"""Phase 3 tests: micro-dollar pricing, token estimation, atomic Lua concurrency, USD budgets & reconciliation."""

from __future__ import annotations

import asyncio
import json
import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from decimal import Decimal

import fakeredis.aioredis
import httpx
import pytest
import respx
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from gateway.api.errors import BudgetExceededError, GatewayError, RateLimitError
from gateway.auth.crypto import generate_virtual_key, hash_virtual_key
from gateway.config import Settings
from gateway.core.context import TenantContext
from gateway.core.redis_client import RedisManager
from gateway.db.models import ApiKey, Base, Organization
from gateway.main import create_app
from gateway.providers.base import CanonicalChatRequest, ChatMessage
from gateway.providers.pricing import PricingCatalog, micros_to_usd, usd_to_micros
from gateway.ratelimit.budgets import SoftAlertDispatcher
from gateway.ratelimit.estimator import TokenEstimator
from gateway.ratelimit.limiter import DistributedRateLimiter


def test_pricing_micro_dollar_precision() -> None:
    catalog = PricingCatalog()
    # gpt-4o: $2.50 / 1M input, $10.00 / 1M output
    # 1000 input + 500 output = 2500 + 5000 = 7500 micro-dollars = $0.007500
    micros = catalog.calculate_cost_micros(
        "openai", "gpt-4o", prompt_tokens=1000, completion_tokens=500
    )
    assert micros == 7500
    assert micros_to_usd(micros) == Decimal("0.007500")
    assert usd_to_micros(Decimal("12.3456")) == 12_345_600
    assert catalog.calculate_cost_micros("local", "llama3.2", prompt_tokens=5000, completion_tokens=5000) == 0


def test_token_estimator_caps_output_reservation() -> None:
    estimator = TokenEstimator(default_output_reserve=512, max_output_reserve=2048)
    req = CanonicalChatRequest(
        model="gpt-4o",
        messages=[ChatMessage(role="user", content="Explain Redis Lua scripts in detail.")],
        max_tokens=16384,
    )
    est = estimator.estimate_chat_request(req, model_name="gpt-4o")
    assert est.prompt_tokens >= 8
    assert est.reserved_output_tokens == 2048
    assert est.total_reserved_tokens == est.prompt_tokens + 2048


async def _make_limiter(
    *, failure_mode: str = "fail_open"
) -> tuple[DistributedRateLimiter, SoftAlertDispatcher, fakeredis.aioredis.FakeRedis]:
    settings = Settings(
        app_env="test",
        auth_enabled=True,
        redis_failure_mode="fail_closed" if failure_mode == "fail_closed" else "fail_open",
    )
    fake_redis = fakeredis.aioredis.FakeRedis(decode_responses=True)
    redis_mgr = RedisManager(settings)
    redis_mgr.client = fake_redis
    alerts = SoftAlertDispatcher(redis_mgr)
    limiter = DistributedRateLimiter(settings, redis_mgr, alerts)
    return limiter, alerts, fake_redis


async def test_atomic_lua_rpm_100_concurrent_burst_zero_overruns() -> None:
    limiter, _, fake_redis = await _make_limiter()
    tenant = TenantContext(
        key_id="key-burst-1",
        org_id="org-burst-1",
        key_name="burst",
        key_prefix="lgw_live_burst",
        rpm_limit=20,
        tpm_limit=1_000_000,
    )

    async def _attempt(idx: int) -> bool:
        try:
            await limiter.check_and_reserve(
                tenant,
                request_id=f"req_burst_{idx}",
                est_tokens=100,
                est_cost_micros=10,
            )
            return True
        except RateLimitError as exc:
            assert exc.code == "rpm_limit_exceeded"
            assert "Retry-After" in exc.headers
            return False

    results = await asyncio.gather(*[_attempt(i) for i in range(100)])
    await fake_redis.aclose()

    assert sum(results) == 20
    assert results.count(False) == 80


async def test_tpm_token_bucket_reservation_and_post_flight_refund() -> None:
    limiter, _, fake_redis = await _make_limiter()
    tenant = TenantContext(
        key_id="key-tpm-1",
        org_id="org-tpm-1",
        key_name="tpm-test",
        key_prefix="lgw_live_tpm",
        rpm_limit=100,
        tpm_limit=1000,
    )

    # Reserve 800 tokens (leaves 200)
    res1 = await limiter.check_and_reserve(
        tenant, request_id="req_tpm_1", est_tokens=800, est_cost_micros=0
    )
    assert res1.tpm_remaining == 200

    # Asking for 500 tokens now must fail with TPM_EXCEEDED
    with pytest.raises(RateLimitError) as exc_info:
        await limiter.check_and_reserve(
            tenant, request_id="req_tpm_2", est_tokens=500, est_cost_micros=0
        )
    assert exc_info.value.code == "tpm_limit_exceeded"

    # Reconcile res1 with actual usage = 100 tokens -> refunds 700 back (total ~900 available)
    await limiter.reconcile(res1, actual_tokens=100, actual_cost_micros=0)

    # Now asking for 500 tokens succeeds cleanly!
    res3 = await limiter.check_and_reserve(
        tenant, request_id="req_tpm_3", est_tokens=500, est_cost_micros=0
    )
    assert res3.tpm_remaining >= 390
    await fake_redis.aclose()


async def test_usd_budget_80pct_soft_alert_dedup_and_100pct_hard_stop() -> None:
    limiter, alerts, fake_redis = await _make_limiter()
    tenant = TenantContext(
        key_id="key-usd-1",
        org_id="org-usd-1",
        key_name="usd-test",
        key_prefix="lgw_live_usd",
        rpm_limit=100,
        tpm_limit=1_000_000,
        daily_budget_usd=Decimal("1.0000"),  # 1,000,000 micro-dollars
    )

    # Spend $0.50 -> under 80%, no alert
    await limiter.check_and_reserve(
        tenant, request_id="req_u1", est_tokens=10, est_cost_micros=500_000
    )
    assert len(alerts.emitted_events) == 0

    # Spend $0.35 -> cumulative $0.85 (>= 80%), alert fires ONCE
    await limiter.check_and_reserve(
        tenant, request_id="req_u2", est_tokens=10, est_cost_micros=350_000
    )
    assert len(alerts.emitted_events) == 1
    assert alerts.emitted_events[0].period == "daily"

    # Spend $0.10 -> cumulative $0.95 (>= 80%), deduplicated so NO second alert!
    await limiter.check_and_reserve(
        tenant, request_id="req_u3", est_tokens=10, est_cost_micros=100_000
    )
    assert len(alerts.emitted_events) == 1

    # Spend $0.10 -> cumulative $1.05 (> $1.00), hard stop 429 budget_exceeded!
    with pytest.raises(BudgetExceededError) as exc_info:
        await limiter.check_and_reserve(
            tenant, request_id="req_u4", est_tokens=10, est_cost_micros=100_000
        )
    assert exc_info.value.status_code == 429
    assert exc_info.value.code == "budget_exceeded"
    await fake_redis.aclose()


async def test_redis_unavailable_fail_open_vs_fail_closed() -> None:
    tenant = TenantContext(
        key_id="key-deg",
        org_id="org-deg",
        key_name="deg",
        key_prefix="lgw_live_deg",
        rpm_limit=10,
    )

    open_settings = Settings(app_env="test", auth_enabled=True, redis_failure_mode="fail_open")
    empty_redis = RedisManager(open_settings)  # client is None
    open_limiter = DistributedRateLimiter(open_settings, empty_redis, SoftAlertDispatcher(empty_redis))
    res = await open_limiter.check_and_reserve(
        tenant, request_id="req_fo", est_tokens=10, est_cost_micros=10
    )
    assert res.bypassed is True

    closed_settings = Settings(app_env="test", auth_enabled=True, redis_failure_mode="fail_closed")
    closed_limiter = DistributedRateLimiter(
        closed_settings, empty_redis, SoftAlertDispatcher(empty_redis)
    )
    with pytest.raises(GatewayError) as exc_info:
        await closed_limiter.check_and_reserve(
            tenant, request_id="req_fc", est_tokens=10, est_cost_micros=10
        )
    assert exc_info.value.status_code == 503


@pytest.fixture
async def e2e_budget_app() -> AsyncIterator[tuple[FastAPI, AsyncClient, str, str, fakeredis.aioredis.FakeRedis]]:
    settings = Settings(
        app_env="test",
        deploy_profile="lite",
        log_level="WARNING",
        auth_enabled=True,
        database_url="sqlite+aiosqlite:///:memory:",
        gateway_key_pepper="phase3-pepper",
        openai_api_key="sk-phase3-openai",
    )
    app = create_app(settings)
    async with app.router.lifespan_context(app):
        fake_redis = fakeredis.aioredis.FakeRedis(decode_responses=True)
        await app.state.redis.close()
        app.state.redis.client = fake_redis

        assert app.state.db.engine is not None
        assert app.state.db.session_factory is not None
        async with app.state.db.engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)

        dev_raw, dev_prefix = generate_virtual_key("live")
        key_id = uuid.uuid4()
        async with app.state.db.session_factory() as session:
            org = Organization(name="Billing Org")
            session.add(org)
            await session.flush()
            session.add(
                ApiKey(
                    id=key_id,
                    org_id=org.id,
                    name="billing-dev-key",
                    key_prefix=dev_prefix,
                    key_hash=hash_virtual_key(dev_raw, settings.gateway_key_pepper),
                    role="developer",
                    scopes=["chat", "embeddings", "models"],
                    rpm_limit=50,
                    tpm_limit=100_000,
                    daily_budget_usd=Decimal("5.0000"),
                )
            )
            await session.commit()

        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
            yield app, ac, dev_raw, str(key_id), fake_redis

        await fake_redis.aclose()


@respx.mock
async def test_e2e_json_sse_cost_reconciliation_and_error_refund(
    e2e_budget_app: tuple[FastAPI, AsyncClient, str, str, fakeredis.aioredis.FakeRedis],
) -> None:
    _, ac, dev_key, key_id, fake_redis = e2e_budget_app
    headers = {"Authorization": f"Bearer {dev_key}"}
    day_str = datetime.now(UTC).strftime("%Y%m%d")
    daily_redis_key = f"lgw:budget:day:key:{key_id}:{day_str}"

    # 1. JSON completion: gpt-4o (1000 prompt + 500 completion = 7500 micros = $0.007500)
    respx.post("https://api.openai.com/v1/chat/completions").mock(
        return_value=httpx.Response(
            200,
            json={
                "id": "cmpl-bill-1",
                "object": "chat.completion",
                "created": 1,
                "model": "gpt-4o",
                "choices": [
                    {
                        "index": 0,
                        "message": {"role": "assistant", "content": "Done"},
                        "finish_reason": "stop",
                    }
                ],
                "usage": {"prompt_tokens": 1000, "completion_tokens": 500, "total_tokens": 1500},
            },
        )
    )
    r_json = await ac.post(
        "/v1/chat/completions",
        headers=headers,
        json={"model": "gpt-4o", "messages": [{"role": "user", "content": "hi"}], "max_tokens": 2000},
    )
    assert r_json.status_code == 200
    assert r_json.headers["X-Gateway-Cost-USD"] == "0.007500"
    assert r_json.headers["X-Gateway-Tokens-Total"] == "1500"
    assert r_json.headers["X-RateLimit-Limit-Requests"] == "50"
    assert int(await fake_redis.get(daily_redis_key)) == 7500

    # 2. SSE stream: gpt-4o (200 prompt + 100 completion = 500 + 1000 = 1500 micros -> total 9000)
    sse_payload = (
        'data: {"id":"cmpl-sse-bill","object":"chat.completion.chunk","created":1,"model":"gpt-4o",'
        '"choices":[{"index":0,"delta":{"role":"assistant","content":"ok"}}]}\n\n'
        'data: {"id":"cmpl-sse-bill","object":"chat.completion.chunk","created":1,"model":"gpt-4o",'
        '"choices":[],"usage":{"prompt_tokens":200,"completion_tokens":100,"total_tokens":300}}\n\n'
        "data: [DONE]\n\n"
    )
    respx.post("https://api.openai.com/v1/chat/completions").mock(
        return_value=httpx.Response(
            200, content=sse_payload.encode(), headers={"content-type": "text/event-stream"}
        )
    )
    r_sse = await ac.post(
        "/v1/chat/completions",
        headers=headers,
        json={"model": "gpt-4o", "messages": [{"role": "user", "content": "stream"}], "stream": True},
    )
    assert r_sse.status_code == 200
    data_lines = [
        json.loads(line[5:].strip())
        for line in r_sse.text.splitlines()
        if line.startswith("data:") and line[5:].strip() != "[DONE]"
    ]
    assert data_lines[-1]["x_gateway"]["cost_usd"] == pytest.approx(0.0015)
    assert int(await fake_redis.get(daily_redis_key)) == 9000

    # 3. Upstream failure -> pre-flight reservation must be refunded completely (stays at 9000!)
    respx.post("https://api.openai.com/v1/chat/completions").mock(
        return_value=httpx.Response(503, json={"error": {"message": "overloaded"}})
    )
    r_fail = await ac.post(
        "/v1/chat/completions",
        headers=headers,
        json={"model": "gpt-4o", "messages": [{"role": "user", "content": "fail"}]},
    )
    assert r_fail.status_code == 502
    assert int(await fake_redis.get(daily_redis_key)) == 9000
