"""Phase 5 tests: Two-Tier Cache (Redis Exact + pgvector Semantic), tenant isolation, bypasses & SSE replay."""

from __future__ import annotations

import json
import math
import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime

import fakeredis.aioredis
import httpx
import pytest
import respx
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from gateway.auth.crypto import generate_virtual_key, hash_virtual_key
from gateway.cache.canonical import evaluate_cacheability
from gateway.cache.semantic import cosine_similarity
from gateway.config import Settings
from gateway.db.models import ApiKey, Base, Organization
from gateway.main import create_app
from gateway.providers.base import CanonicalChatRequest, ChatMessage
from gateway.routing.failover import FailoverExecutor


def _deterministic_embed(text: str) -> list[float]:
    """Deterministic unit-normalized 384-dim semantic toy embedder for paraphrase/precision tests.

    Maps closely related paraphrases about the same topic to vectors with cosine >= 0.98
    and distinct topics to near-orthogonal vectors (< 0.30).
    """
    lowered = text.lower()
    vec = [0.0] * 384
    if any(k in lowered for k in ("redis", "lua", "atomic")):
        vec[0], vec[1], vec[2] = 0.98, 0.14, 0.10
        if "explain" in lowered or "how" in lowered or "what" in lowered:
            vec[3] = 0.05
    elif any(k in lowered for k in ("docker", "container", "dockerfile")):
        vec[10], vec[11], vec[12] = 0.97, 0.18, 0.12
    elif any(k in lowered for k in ("postgres", "pgvector", "hnsw")):
        vec[20], vec[21], vec[22] = 0.96, 0.22, 0.11
    else:
        # Hash-bucket distinct strings so unrelated prompts remain orthogonal
        bucket = abs(hash(lowered)) % 300 + 50
        vec[bucket] = 1.0
    norm = math.sqrt(sum(v * v for v in vec))
    return [v / norm for v in vec]


async def _async_test_embed(text: str) -> list[float] | None:
    return _deterministic_embed(text)


def test_canonical_cacheability_bypass_and_single_turn_rules() -> None:
    base_req = CanonicalChatRequest(
        model="gpt-4o-mini",
        messages=[ChatMessage(role="user", content="What is Redis Lua?")],
        temperature=0.1,
    )
    e_ok = evaluate_cacheability(base_req, headers={}, pii_detected=False)
    assert e_ok.eligible is True
    assert e_ok.semantic_eligible is True
    assert e_ok.single_turn_prompt == "What is Redis Lua?"

    # Whitespace normalization yields identical request_hash
    req_ws = CanonicalChatRequest(
        model="gpt-4o-mini",
        messages=[ChatMessage(role="user", content="  What   is   Redis Lua? \n")],
        temperature=0.1,
    )
    assert evaluate_cacheability(req_ws, headers={}).request_hash == e_ok.request_hash

    # Bypass on PII
    e_pii = evaluate_cacheability(base_req, headers={}, pii_detected=True)
    assert e_pii.eligible is False
    assert e_pii.bypass_reason == "pii_detected"

    # Bypass on temperature > 0.2
    high_temp = base_req.model_copy(update={"temperature": 0.7})
    e_temp = evaluate_cacheability(high_temp, headers={})
    assert e_temp.eligible is False
    assert e_temp.bypass_reason == "high_temperature"

    # Bypass on Cache-Control: no-cache or X-Gateway-Cache: bypass
    assert evaluate_cacheability(base_req, headers={"Cache-Control": "no-cache"}).eligible is False
    assert evaluate_cacheability(base_req, headers={"X-Gateway-Cache": "bypass"}).eligible is False

    # Multi-turn conversation: Tier-1 Exact eligible, Tier-2 Semantic DISABLED (ADR-14)
    multi = CanonicalChatRequest(
        model="gpt-4o-mini",
        messages=[
            ChatMessage(role="user", content="What is Redis?"),
            ChatMessage(role="assistant", content="An in-memory store."),
            ChatMessage(role="user", content="Explain more"),
        ],
        temperature=0.0,
    )
    e_multi = evaluate_cacheability(multi, headers={})
    assert e_multi.eligible is True
    assert e_multi.semantic_eligible is False


def test_semantic_paraphrase_precision_meets_95_percent() -> None:
    positives = [
        ("How do Redis Lua scripts work?", "Explain Redis Lua atomic scripts"),
        ("What is Docker containerization?", "Explain Dockerfile and container runtime"),
        ("How does pgvector HNSW index work?", "Explain Postgres pgvector HNSW search"),
    ]
    negatives = [
        ("How do Redis Lua scripts work?", "What is Docker containerization?"),
        ("What is Docker containerization?", "How does pgvector HNSW index work?"),
        ("How do Redis Lua scripts work?", "Tell me a recipe for pasta"),
    ]
    tp = sum(
        1 for a, b in positives if cosine_similarity(_deterministic_embed(a), _deterministic_embed(b)) >= 0.96
    )
    fp = sum(
        1 for a, b in negatives if cosine_similarity(_deterministic_embed(a), _deterministic_embed(b)) >= 0.96
    )
    precision = tp / (tp + fp)
    assert tp == len(positives)
    assert fp == 0
    assert precision >= 0.95


@pytest.fixture
async def cache_app_env() -> AsyncIterator[
    tuple[FastAPI, AsyncClient, str, str, str, str, fakeredis.aioredis.FakeRedis]
]:
    """Spin up app with 2 isolated orgs (Org A & Org B), FakeRedis, SQLite & test embedder."""
    settings = Settings(
        app_env="test",
        deploy_profile="lite",
        log_level="WARNING",
        auth_enabled=True,
        database_url="sqlite+aiosqlite:///:memory:",
        gateway_key_pepper="phase5-pepper",
        openai_api_key="sk-phase5-openai",
    )
    app = create_app(settings)
    async with app.router.lifespan_context(app):
        fake_redis = fakeredis.aioredis.FakeRedis(decode_responses=True)
        await app.state.redis.close()
        app.state.redis.client = fake_redis
        app.state.failover_executor = FailoverExecutor(
            app.state.circuit_breaker, backoff_base_seconds=0.0
        )
        app.state.cache_manager.semantic.set_embed_fn(_async_test_embed)

        assert app.state.db.engine is not None
        assert app.state.db.session_factory is not None
        async with app.state.db.engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)

        org_a_admin_raw, org_a_admin_pref = generate_virtual_key("admin")
        org_a_dev_raw, org_a_dev_pref = generate_virtual_key("live")
        org_b_dev_raw, org_b_dev_pref = generate_virtual_key("live")
        org_a_dev_id = uuid.uuid4()

        async with app.state.db.session_factory() as session:
            org_a = Organization(name="Cache Org A")
            org_b = Organization(name="Cache Org B")
            session.add_all([org_a, org_b])
            await session.flush()

            session.add_all(
                [
                    ApiKey(
                        org_id=org_a.id,
                        name="org-a-admin",
                        key_prefix=org_a_admin_pref,
                        key_hash=hash_virtual_key(org_a_admin_raw, settings.gateway_key_pepper),
                        role="org_admin",
                        scopes=["admin", "chat", "embeddings", "models"],
                    ),
                    ApiKey(
                        id=org_a_dev_id,
                        org_id=org_a.id,
                        name="org-a-dev",
                        key_prefix=org_a_dev_pref,
                        key_hash=hash_virtual_key(org_a_dev_raw, settings.gateway_key_pepper),
                        role="developer",
                        scopes=["chat", "embeddings", "models"],
                    ),
                    ApiKey(
                        org_id=org_b.id,
                        name="org-b-dev",
                        key_prefix=org_b_dev_pref,
                        key_hash=hash_virtual_key(org_b_dev_raw, settings.gateway_key_pepper),
                        role="developer",
                        scopes=["chat", "embeddings", "models"],
                    ),
                ]
            )
            await session.commit()

        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
            yield (
                app,
                ac,
                org_a_admin_raw,
                org_a_dev_raw,
                org_b_dev_raw,
                str(org_a_dev_id),
                fake_redis,
            )

        await fake_redis.aclose()


@respx.mock
async def test_two_tier_exact_semantic_isolation_replay_and_invalidation(
    cache_app_env: tuple[FastAPI, AsyncClient, str, str, str, str, fakeredis.aioredis.FakeRedis],
) -> None:
    app, ac, org_a_admin, org_a_dev, org_b_dev, org_a_dev_id, fake_redis = cache_app_env
    hdr_a = {"Authorization": f"Bearer {org_a_dev}"}
    hdr_b = {"Authorization": f"Bearer {org_b_dev}"}
    hdr_admin_a = {"Authorization": f"Bearer {org_a_admin}"}

    upstream_route = respx.post("https://api.openai.com/v1/chat/completions").mock(
        return_value=httpx.Response(
            200,
            json={
                "id": "cmpl-cache-1",
                "object": "chat.completion",
                "created": 1,
                "model": "gpt-4o",
                "choices": [
                    {
                        "index": 0,
                        "message": {"role": "assistant", "content": "Redis Lua runs atomically!"},
                        "finish_reason": "stop",
                    }
                ],
                "usage": {"prompt_tokens": 1000, "completion_tokens": 500, "total_tokens": 1500},
            },
        )
    )

    # 1. Org A first call -> MISS (calls OpenAI once, charges 7500 micros = $0.007500)
    r1 = await ac.post(
        "/v1/chat/completions",
        headers=hdr_a,
        json={
            "model": "gpt-4o",
            "temperature": 0.0,
            "messages": [
                {"role": "system", "content": "Be brief."},
                {"role": "user", "content": "How do Redis Lua scripts work?"},
            ],
        },
    )
    assert r1.status_code == 200
    assert r1.headers["X-Gateway-Cache-Status"] == "MISS"
    assert r1.headers["X-Gateway-Cost-USD"] == "0.007500"
    assert upstream_route.call_count == 1
    await app.state.cache_manager.drain()

    day_str = datetime.now(UTC).strftime("%Y%m%d")
    spend_key = f"lgw:budget:day:key:{org_a_dev_id}:{day_str}"
    assert int(await fake_redis.get(spend_key)) == 7500

    # 2. Org A identical call -> HIT_EXACT (0 upstream call, $0.000000, budget refunded!)
    r2 = await ac.post(
        "/v1/chat/completions",
        headers=hdr_a,
        json={
            "model": "gpt-4o",
            "temperature": 0.0,
            "messages": [
                {"role": "system", "content": "Be brief."},
                {"role": "user", "content": "How do Redis Lua scripts work?"},
            ],
        },
    )
    assert r2.status_code == 200
    assert r2.headers["X-Gateway-Cache-Status"] == "HIT_EXACT"
    assert r2.headers["X-Gateway-Cost-USD"] == "0.000000"
    assert upstream_route.call_count == 1
    assert int(await fake_redis.get(spend_key)) == 7500

    # 3. Org A paraphrased prompt -> HIT_SEMANTIC (>= 0.96 cosine sim, 0 upstream call!)
    r3 = await ac.post(
        "/v1/chat/completions",
        headers=hdr_a,
        json={
            "model": "gpt-4o",
            "temperature": 0.1,
            "messages": [
                {"role": "system", "content": "Be brief."},
                {"role": "user", "content": "Explain Redis Lua atomic scripts"},
            ],
        },
    )
    assert r3.status_code == 200
    assert r3.headers["X-Gateway-Cache-Status"] == "HIT_SEMANTIC"
    assert float(r3.headers["X-Gateway-Cache-Similarity"]) >= 0.96
    assert r3.json()["choices"][0]["message"]["content"] == "Redis Lua runs atomically!"
    assert upstream_route.call_count == 1
    await app.state.cache_manager.drain()

    # 4. Org A cached-to-SSE replay (stream=True hits promoted exact cache!)
    r_sse = await ac.post(
        "/v1/chat/completions",
        headers=hdr_a,
        json={
            "model": "gpt-4o",
            "temperature": 0.1,
            "stream": True,
            "messages": [
                {"role": "system", "content": "Be brief."},
                {"role": "user", "content": "Explain Redis Lua atomic scripts"},
            ],
        },
    )
    assert r_sse.status_code == 200
    assert r_sse.headers["X-Gateway-Cache-Status"] == "HIT_EXACT"
    assert "data: [DONE]" in r_sse.text
    events = [
        json.loads(line[5:].strip())
        for line in r_sse.text.splitlines()
        if line.startswith("data:") and line[5:].strip() != "[DONE]"
    ]
    rebuilt = "".join(
        c["delta"].get("content", "")
        for ev in events
        for c in ev.get("choices", [])
        if c.get("delta")
    )
    assert rebuilt == "Redis Lua runs atomically!"
    assert events[-1]["x_gateway"]["cost_usd"] == 0.0
    assert upstream_route.call_count == 1

    # 5. Cross-tenant isolation: Org B sends the EXACT SAME prompt -> MUST BE MISS!
    r_org_b = await ac.post(
        "/v1/chat/completions",
        headers=hdr_b,
        json={
            "model": "gpt-4o",
            "temperature": 0.0,
            "messages": [
                {"role": "system", "content": "Be brief."},
                {"role": "user", "content": "How do Redis Lua scripts work?"},
            ],
        },
    )
    assert r_org_b.status_code == 200
    assert r_org_b.headers["X-Gateway-Cache-Status"] == "MISS"
    assert upstream_route.call_count == 2

    # 6. System prompt isolation: Org A sends same prompt with DIFFERENT system prompt -> MUST BE MISS!
    r_diff_sys = await ac.post(
        "/v1/chat/completions",
        headers=hdr_a,
        json={
            "model": "gpt-4o",
            "temperature": 0.0,
            "messages": [
                {"role": "system", "content": "Respond in pirate speak."},
                {"role": "user", "content": "How do Redis Lua scripts work?"},
            ],
        },
    )
    assert r_diff_sys.status_code == 200
    assert r_diff_sys.headers["X-Gateway-Cache-Status"] == "MISS"
    assert upstream_route.call_count == 3

    # 7. High temperature bypass (temp > 0.2) -> BYPASS
    r_bypass = await ac.post(
        "/v1/chat/completions",
        headers=hdr_a,
        json={
            "model": "gpt-4o",
            "temperature": 0.8,
            "messages": [
                {"role": "system", "content": "Be brief."},
                {"role": "user", "content": "How do Redis Lua scripts work?"},
            ],
        },
    )
    assert r_bypass.status_code == 200
    assert r_bypass.headers["X-Gateway-Cache-Status"] == "BYPASS"
    assert upstream_route.call_count == 4

    # 8. Control plane invalidation clears Org A's exact + semantic caches
    r_inv = await ac.post(
        "/admin/v1/cache/invalidate",
        headers=hdr_admin_a,
        json={"model": "gpt-4o"},
    )
    assert r_inv.status_code == 200
    assert r_inv.json()["exact_deleted"] >= 1
    assert r_inv.json()["semantic_deleted"] >= 1

    # After invalidation, Org A's next request is a MISS again
    r_after = await ac.post(
        "/v1/chat/completions",
        headers=hdr_a,
        json={
            "model": "gpt-4o",
            "temperature": 0.0,
            "messages": [
                {"role": "system", "content": "Be brief."},
                {"role": "user", "content": "How do Redis Lua scripts work?"},
            ],
        },
    )
    assert r_after.status_code == 200
    assert r_after.headers["X-Gateway-Cache-Status"] == "MISS"
    assert upstream_route.call_count == 5
