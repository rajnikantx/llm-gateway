"""Phase 4 tests: shared Redis circuit breakers, EWMA/cost/alias routing, SSE failover & 20% outage chaos."""

from __future__ import annotations

import json
import random
from collections.abc import AsyncIterator

import fakeredis.aioredis
import httpx
import pytest
import respx
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from gateway.auth.crypto import generate_virtual_key, hash_virtual_key
from gateway.config import Settings
from gateway.core.context import TenantContext
from gateway.core.redis_client import RedisManager
from gateway.db.models import ApiKey, Base, Organization
from gateway.main import create_app
from gateway.providers.base import (
    CanonicalChatRequest,
    CanonicalChatResponse,
    CanonicalEmbeddingRequest,
    CanonicalEmbeddingResponse,
    CanonicalStreamChunk,
    ChatCompletionChoice,
    ChatCompletionChunkChoice,
    ChatCompletionDelta,
    ChatMessage,
    ProviderCallError,
    UsageInfo,
)
from gateway.routing.circuit_breaker import SharedCircuitBreaker
from gateway.routing.failover import FailoverExecutor
from gateway.routing.router import RouteCandidate


async def test_shared_redis_circuit_breaker_multi_worker_sync_and_half_open_probe() -> None:
    fake_redis = fakeredis.aioredis.FakeRedis(decode_responses=True)
    settings = Settings(app_env="test")

    # Simulate 2 independent Uvicorn workers sharing the same Redis
    rm_a = RedisManager(settings)
    rm_b = RedisManager(settings)
    rm_a.client = fake_redis
    rm_b.client = fake_redis

    worker_a = SharedCircuitBreaker(rm_a, failure_threshold=5, cooldown_ms=30_000)
    worker_b = SharedCircuitBreaker(rm_b, failure_threshold=5, cooldown_ms=30_000)

    t0 = 1_700_000_000_000
    assert await worker_a.allow_request("openai", "gpt-4o", now_ms=t0) is True

    # Worker A records 5 consecutive failures -> trips circuit OPEN
    for i in range(4):
        st = await worker_a.record_failure("openai", "gpt-4o", now_ms=t0 + i * 100)
        assert st == "CLOSED"
    st5 = await worker_a.record_failure("openai", "gpt-4o", now_ms=t0 + 500)
    assert st5 == "OPEN"

    # Worker B IMMEDIATELY sees circuit OPEN (shared Redis state!)
    assert await worker_b.allow_request("openai", "gpt-4o", now_ms=t0 + 1000) is False

    # After 30s cooldown, HALF_OPEN allows EXACTLY 1 probe across both workers
    t_after = t0 + 500 + 30_000
    assert await worker_b.allow_request("openai", "gpt-4o", now_ms=t_after) is True
    assert await worker_a.allow_request("openai", "gpt-4o", now_ms=t_after + 10) is False

    # Probe succeeds -> circuit resets to CLOSED and records EWMA TTFT
    await worker_b.record_success("openai", "gpt-4o", ttft_ms=120.0, now_ms=t_after + 50)
    snap = await worker_a.get_status("openai", "gpt-4o")
    assert snap.state == "CLOSED"
    assert snap.fail_count == 0
    assert snap.ewma_ttft_ms == pytest.approx(120.0)
    assert await worker_a.allow_request("openai", "gpt-4o", now_ms=t_after + 60) is True

    # Second success updates EWMA: 0.2 * 220 + 0.8 * 120 = 140.0
    await worker_a.record_success("openai", "gpt-4o", ttft_ms=220.0, now_ms=t_after + 100)
    assert await worker_b.get_ewma_ttft("openai", "gpt-4o") == pytest.approx(140.0)
    await fake_redis.aclose()


class _FakeAdapter:
    """Deterministic programmable adapter for failover, mid-stream drop, and chaos tests."""

    def __init__(
        self,
        provider_name: str,
        *,
        fail_rate: float = 0.0,
        non_retryable: bool = False,
        mid_stream_drop: bool = False,
        latency_ms: float = 10.0,
        rng: random.Random | None = None,
    ) -> None:
        self.provider_name = provider_name
        self.fail_rate = fail_rate
        self.non_retryable = non_retryable
        self.mid_stream_drop = mid_stream_drop
        self.latency_ms = latency_ms
        self.calls = 0
        self._rng = rng or random.Random(42)

    async def chat_completions(
        self, req: CanonicalChatRequest, *, upstream_model: str, org_id: str | None = None
    ) -> CanonicalChatResponse:
        _ = org_id
        self.calls += 1
        if self.non_retryable:
            raise ProviderCallError(
                "Invalid prompt parameter",
                provider=self.provider_name,
                status_code=400,
                code="upstream_bad_request",
                retryable=False,
            )
        if self.fail_rate > 0 and self._rng.random() < self.fail_rate:
            raise ProviderCallError(
                "Provider 503 outage",
                provider=self.provider_name,
                status_code=503,
                code="upstream_server_error",
                retryable=True,
            )
        return CanonicalChatResponse(
            model=upstream_model,
            choices=[
                ChatCompletionChoice(
                    index=0,
                    message=ChatMessage(role="assistant", content=f"ok from {self.provider_name}"),
                    finish_reason="stop",
                )
            ],
            usage=UsageInfo(prompt_tokens=10, completion_tokens=5, total_tokens=15),
        )

    async def chat_completions_stream(
        self, req: CanonicalChatRequest, *, upstream_model: str, org_id: str | None = None
    ) -> AsyncIterator[CanonicalStreamChunk]:
        _ = org_id
        self.calls += 1
        if self.fail_rate >= 1.0:
            raise ProviderCallError(
                "Pre-first-token 503",
                provider=self.provider_name,
                status_code=503,
                retryable=True,
            )
        yield CanonicalStreamChunk(
            id="cmpl-stream-1",
            model=upstream_model,
            choices=[
                ChatCompletionChunkChoice(
                    index=0, delta=ChatCompletionDelta(role="assistant", content="part-1 ")
                )
            ],
        )
        if self.mid_stream_drop:
            raise ProviderCallError(
                "Connection reset mid-stream",
                provider=self.provider_name,
                status_code=502,
                retryable=True,
            )
        yield CanonicalStreamChunk(
            id="cmpl-stream-1",
            model=upstream_model,
            choices=[
                ChatCompletionChunkChoice(
                    index=0, delta=ChatCompletionDelta(content="part-2"), finish_reason="stop"
                )
            ],
        )

    async def embeddings(
        self, req: CanonicalEmbeddingRequest, *, upstream_model: str, org_id: str | None = None
    ) -> CanonicalEmbeddingResponse:
        _ = org_id
        raise NotImplementedError

    def supported_models(self) -> list[str]:
        return []


async def test_client_400_never_trips_cb_or_triggers_failover() -> None:
    fake_redis = fakeredis.aioredis.FakeRedis(decode_responses=True)
    rm = RedisManager(Settings(app_env="test"))
    rm.client = fake_redis
    cb = SharedCircuitBreaker(rm, failure_threshold=2)
    executor = FailoverExecutor(cb, backoff_base_seconds=0.0)

    primary = _FakeAdapter("openai", non_retryable=True)
    secondary = _FakeAdapter("anthropic", fail_rate=0.0)
    candidates = [
        RouteCandidate("openai", "gpt-4o", primary),
        RouteCandidate("anthropic", "claude-3-5-sonnet-latest", secondary),
    ]
    req = CanonicalChatRequest(model="gpt-4o", messages=[ChatMessage(role="user", content="bad")])

    for _ in range(3):
        with pytest.raises(ProviderCallError) as exc_info:
            await executor.execute_json(req, candidates, max_retries_per_candidate=2)
        assert exc_info.value.status_code == 400

    # Secondary never called, and primary CB stays CLOSED with 0 failures!
    assert secondary.calls == 0
    snap = await cb.get_status("openai", "gpt-4o")
    assert snap.state == "CLOSED"
    assert snap.fail_count == 0
    await fake_redis.aclose()


async def test_20_percent_simulated_outage_chaos_achieves_99_5_plus_uptime() -> None:
    fake_redis = fakeredis.aioredis.FakeRedis(decode_responses=True)
    rm = RedisManager(Settings(app_env="test"))
    rm.client = fake_redis
    cb = SharedCircuitBreaker(rm, failure_threshold=5, cooldown_ms=30_000)
    executor = FailoverExecutor(cb, backoff_base_seconds=0.0)

    rng = random.Random(1337)
    primary = _FakeAdapter("groq", fail_rate=0.20, rng=rng)
    secondary = _FakeAdapter("openai", fail_rate=0.0, rng=rng)
    candidates = [
        RouteCandidate("groq", "llama-3.1-8b-instant", primary),
        RouteCandidate("openai", "gpt-4o-mini", secondary),
    ]
    req = CanonicalChatRequest(model="fast", messages=[ChatMessage(role="user", content="chaos")])

    total_requests = 200
    successes = 0
    fallbacks = 0
    for _ in range(total_requests):
        res = await executor.execute_json(req, candidates, max_retries_per_candidate=1)
        if res.response.choices[0].message.text_content().startswith("ok from"):
            successes += 1
        if res.fallback_count > 0:
            fallbacks += 1

    uptime = successes / total_requests
    assert uptime >= 0.995
    assert fallbacks > 0
    assert secondary.calls > 0
    await fake_redis.aclose()


@pytest.fixture
async def routing_app_env() -> AsyncIterator[tuple[FastAPI, AsyncClient, str, str]]:
    settings = Settings(
        app_env="test",
        deploy_profile="lite",
        log_level="WARNING",
        auth_enabled=True,
        database_url="sqlite+aiosqlite:///:memory:",
        gateway_key_pepper="phase4-pepper",
        openai_api_key="sk-test-openai",
        groq_api_key="gsk-test-groq",
        gemini_api_key="AIza-test-gemini",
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

        admin_raw, admin_prefix = generate_virtual_key("admin")
        dev_raw, dev_prefix = generate_virtual_key("live")
        async with app.state.db.session_factory() as session:
            org = Organization(name="Routing Org")
            session.add(org)
            await session.flush()
            session.add(
                ApiKey(
                    org_id=org.id,
                    name="routing-admin",
                    key_prefix=admin_prefix,
                    key_hash=hash_virtual_key(admin_raw, settings.gateway_key_pepper),
                    role="super_admin",
                    scopes=["admin", "chat", "embeddings", "models"],
                )
            )
            session.add(
                ApiKey(
                    org_id=org.id,
                    name="routing-dev",
                    key_prefix=dev_prefix,
                    key_hash=hash_virtual_key(dev_raw, settings.gateway_key_pepper),
                    role="developer",
                    scopes=["chat", "embeddings", "models"],
                )
            )
            await session.commit()

        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
            yield app, ac, admin_raw, dev_raw

        await fake_redis.aclose()


@respx.mock
async def test_pre_first_token_sse_failover_and_ewma_cost_routing(
    routing_app_env: tuple[FastAPI, AsyncClient, str, str],
) -> None:
    app, ac, admin_key, dev_key = routing_app_env
    dev_hdr = {"Authorization": f"Bearer {dev_key}"}
    admin_hdr = {"Authorization": f"Bearer {admin_key}"}

    # 1. Pre-first-token SSE failover on alias "fast":
    #    Primary (groq) returns 503, secondary (gemini) fails with 503, tertiary (openai) streams 200!
    respx.post("https://api.groq.com/openai/v1/chat/completions").mock(
        return_value=httpx.Response(503, json={"error": {"message": "groq down"}})
    )
    respx.post(
        "https://generativelanguage.googleapis.com/v1beta/models/gemini-2.0-flash:streamGenerateContent?alt=sse"
    ).mock(return_value=httpx.Response(503, json={"error": {"message": "gemini down"}}))

    openai_sse = (
        'data: {"id":"cmpl-fb-1","object":"chat.completion.chunk","created":1,"model":"gpt-4o-mini",'
        '"choices":[{"index":0,"delta":{"role":"assistant","content":"Saved by OpenAI!"}}]}\n\n'
        'data: {"id":"cmpl-fb-1","object":"chat.completion.chunk","created":1,"model":"gpt-4o-mini",'
        '"choices":[],"usage":{"prompt_tokens":6,"completion_tokens":4,"total_tokens":10}}\n\n'
        "data: [DONE]\n\n"
    )
    respx.post("https://api.openai.com/v1/chat/completions").mock(
        return_value=httpx.Response(
            200, content=openai_sse.encode(), headers={"content-type": "text/event-stream"}
        )
    )

    r_sse = await ac.post(
        "/v1/chat/completions",
        headers=dev_hdr,
        json={"model": "fast", "messages": [{"role": "user", "content": "hi"}], "stream": True},
    )
    assert r_sse.status_code == 200
    assert r_sse.headers["X-Gateway-Provider"] == "openai"
    assert r_sse.headers["X-Gateway-Model"] == "gpt-4o-mini"
    assert int(r_sse.headers["X-Gateway-Fallback-Count"]) == 2
    assert "Saved by OpenAI!" in r_sse.text

    # 2. Seed clean EWMA latencies: openai=450ms, gemini=180ms, groq=60ms -> latency strategy picks groq!
    assert app.state.redis.client is not None
    await app.state.redis.client.delete(
        "lgw:ewma:ttft:openai:gpt-4o-mini",
        "lgw:ewma:ttft:gemini:gemini-2.0-flash",
        "lgw:ewma:ttft:groq:llama-3.1-8b-instant",
    )
    await app.state.circuit_breaker.record_success("openai", "gpt-4o-mini", ttft_ms=450.0)
    await app.state.circuit_breaker.record_success("gemini", "gemini-2.0-flash", ttft_ms=180.0)
    await app.state.circuit_breaker.record_success("groq", "llama-3.1-8b-instant", ttft_ms=60.0)

    cands_lat, _ = await app.state.routing_engine.resolve_candidates(
        CanonicalChatRequest(model="fast", messages=[ChatMessage(role="user", content="speed")]),
        TenantContext(key_id="k", org_id="o", key_name="n", key_prefix="p"),
        strategy_override="latency",
    )
    assert cands_lat[0].provider == "groq"
    assert cands_lat[1].provider == "gemini"
    assert cands_lat[2].provider == "openai"

    # 3. Cost strategy on "cheap" picks local/llama3.2 ($0) first, then groq ($0.05/$0.08)!
    cands_cost, _ = await app.state.routing_engine.resolve_candidates(
        CanonicalChatRequest(model="cheap", messages=[ChatMessage(role="user", content="save")]),
        TenantContext(key_id="k", org_id="o", key_name="n", key_prefix="p"),
        strategy_override="cost",
    )
    assert cands_cost[0].provider == "local"
    assert cands_cost[1].provider == "groq"

    # 4. Control Plane: create routing policy, inspect provider health & reset circuit breaker
    r_pol = await ac.post(
        "/admin/v1/routing/policies",
        headers=admin_hdr,
        json={
            "name": "low-latency-policy",
            "strategy": "latency",
            "aliases": {"fast": ["groq/llama-3.1-8b-instant", "openai/gpt-4o-mini"]},
            "max_retries": 2,
        },
    )
    assert r_pol.status_code == 201
    assert r_pol.json()["strategy"] == "latency"

    r_health = await ac.get("/admin/v1/providers/health", headers=admin_hdr)
    assert r_health.status_code == 200
    groq_health = next(
        h for h in r_health.json() if h["provider"] == "groq" and h["model"] == "llama-3.1-8b-instant"
    )
    assert groq_health["ewma_ttft_ms"] == pytest.approx(60.0)

    r_reset = await ac.post(
        "/admin/v1/providers/groq/llama-3.1-8b-instant/circuit/reset",
        headers=admin_hdr,
    )
    assert r_reset.status_code == 200
    assert r_reset.json()["state"] == "CLOSED"


async def test_mid_stream_drop_emits_partial_error_and_records_cb_failure(
    routing_app_env: tuple[FastAPI, AsyncClient, str, str],
) -> None:
    app, ac, _, dev_key = routing_app_env
    # Replace openai adapter with a mid-stream-dropping fake adapter
    dropping = _FakeAdapter("openai", mid_stream_drop=True)
    app.state.provider_registry._adapters["openai"] = dropping

    resp = await ac.post(
        "/v1/chat/completions",
        headers={"Authorization": f"Bearer {dev_key}"},
        json={"model": "openai/gpt-4o", "messages": [{"role": "user", "content": "drop"}], "stream": True},
    )
    assert resp.status_code == 200
    assert "part-1 " in resp.text
    assert "event: error" in resp.text
    err_lines = [
        json.loads(line[5:].strip())
        for line in resp.text.splitlines()
        if line.startswith("data:") and '"partial":true' in line.replace(" ", "")
    ]
    assert len(err_lines) == 1
    assert err_lines[0]["error"]["partial"] is True

    snap = await app.state.circuit_breaker.get_status("openai", "gpt-4o")
    assert snap.fail_count == 1
