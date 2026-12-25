"""Phase 2 tests: HMAC virtual keys, O(1) Redis cache, rotation, instant revocation, RBAC & allowlists."""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock

import fakeredis.aioredis
import httpx
import pytest
import respx
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from gateway.auth.crypto import generate_virtual_key, hash_virtual_key, verify_virtual_key_hash
from gateway.config import Settings
from gateway.db.models import ApiKey, Base, Organization
from gateway.main import create_app


def test_virtual_key_crypto_and_pepper_isolation() -> None:
    live_raw, live_prefix = generate_virtual_key("live")
    admin_raw, admin_prefix = generate_virtual_key("admin")

    assert live_raw.startswith("lgw_live_")
    assert live_raw.startswith(live_prefix)
    assert admin_raw.startswith("lgw_admin_")
    assert admin_raw.startswith(admin_prefix)
    assert live_raw != admin_raw

    h1 = hash_virtual_key(live_raw, "pepper-one")
    h2 = hash_virtual_key(live_raw, "pepper-two")
    assert len(h1) == 64
    assert h1 != h2
    assert verify_virtual_key_hash(live_raw, h1, "pepper-one") is True
    assert verify_virtual_key_hash(live_raw, h1, "pepper-two") is False


@pytest.fixture
async def auth_app_env() -> AsyncIterator[tuple[FastAPI, AsyncClient, str, uuid.UUID]]:
    """Spin up app with real in-memory async SQLite + FakeRedis + bootstrap super_admin key."""
    settings = Settings(
        app_env="test",
        deploy_profile="lite",
        log_level="WARNING",
        auth_enabled=True,
        database_url="sqlite+aiosqlite:///:memory:",
        gateway_key_pepper="test-pepper-super-secret",
        openai_api_key="sk-test-openai-hidden",
    )
    app = create_app(settings)

    async with app.router.lifespan_context(app):
        # Swap in FakeRedis for deterministic O(1) Redis cache & invalidation tests
        fake_redis = fakeredis.aioredis.FakeRedis(decode_responses=True)
        await app.state.redis.close()
        app.state.redis.client = fake_redis

        # Create schema on in-memory SQLite
        assert app.state.db.engine is not None
        assert app.state.db.session_factory is not None
        async with app.state.db.engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)

        # Bootstrap Org A + super_admin key
        super_raw, super_prefix = generate_virtual_key("admin")
        org_a = Organization(name="Org Alpha")
        async with app.state.db.session_factory() as session:
            session.add(org_a)
            await session.flush()
            org_a_id = org_a.id
            session.add(
                ApiKey(
                    org_id=org_a_id,
                    name="platform-super-admin",
                    key_prefix=super_prefix,
                    key_hash=hash_virtual_key(super_raw, settings.gateway_key_pepper),
                    role="super_admin",
                    scopes=["admin", "chat", "embeddings", "models"],
                )
            )
            await session.commit()

        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
            yield app, ac, super_raw, org_a_id

        await fake_redis.aclose()


async def test_missing_or_invalid_bearer_returns_401(
    auth_app_env: tuple[FastAPI, AsyncClient, str, uuid.UUID],
) -> None:
    _, ac, _, _ = auth_app_env
    r_missing = await ac.get("/v1/models")
    assert r_missing.status_code == 401
    assert r_missing.json()["error"]["type"] == "authentication_error"

    r_bad = await ac.get("/v1/models", headers={"Authorization": "Bearer lgw_live_not_real"})
    assert r_bad.status_code == 401


@respx.mock
async def test_key_lifecycle_redis_o1_cache_allowlist_and_instant_revocation(
    auth_app_env: tuple[FastAPI, AsyncClient, str, uuid.UUID],
) -> None:
    app, ac, super_key, org_a_id = auth_app_env
    admin_hdr = {"Authorization": f"Bearer {super_key}"}

    respx.post("https://api.openai.com/v1/chat/completions").mock(
        return_value=httpx.Response(
            200,
            json={
                "id": "cmpl-auth-1",
                "object": "chat.completion",
                "created": 1,
                "model": "gpt-4o-mini",
                "choices": [
                    {
                        "index": 0,
                        "message": {"role": "assistant", "content": "Authorized!"},
                        "finish_reason": "stop",
                    }
                ],
                "usage": {"prompt_tokens": 5, "completion_tokens": 2, "total_tokens": 7},
            },
        )
    )

    # 1. Create team + developer virtual key restricted to gpt-4o-mini only
    r_team = await ac.post(
        f"/admin/v1/orgs/{org_a_id}/teams",
        headers=admin_hdr,
        json={"name": "Payments Team", "daily_budget_usd": "20.00"},
    )
    assert r_team.status_code == 201
    team_id = r_team.json()["id"]

    r_key = await ac.post(
        "/admin/v1/keys",
        headers=admin_hdr,
        json={
            "org_id": str(org_a_id),
            "team_id": team_id,
            "name": "payments-svc",
            "role": "developer",
            "allowed_models": ["gpt-4o-mini"],
            "rpm_limit": 120,
        },
    )
    assert r_key.status_code == 201
    created = r_key.json()
    dev_key = created["api_key"]
    dev_key_id = created["id"]
    assert dev_key.startswith("lgw_live_")

    # Verify list_keys never exposes raw key or key_hash
    r_list = await ac.get("/admin/v1/keys", headers=admin_hdr)
    assert r_list.status_code == 200
    assert "api_key" not in r_list.json()[0]
    assert "key_hash" not in r_list.json()[0]

    dev_hdr = {"Authorization": f"Bearer {dev_key}"}

    # 2. First call hits DB and populates Redis cache
    r_ok = await ac.post(
        "/v1/chat/completions",
        headers=dev_hdr,
        json={"model": "gpt-4o-mini", "messages": [{"role": "user", "content": "hi"}]},
    )
    assert r_ok.status_code == 200
    assert r_ok.json()["choices"][0]["message"]["content"] == "Authorized!"

    # 3. Second call must be served purely from Redis O(1) cache without touching DB!
    spy_db_lookup = AsyncMock(side_effect=AssertionError("Should have hit Redis cache!"))
    original_db_lookup = app.state.key_store._lookup_from_db
    app.state.key_store._lookup_from_db = spy_db_lookup
    try:
        r_cached = await ac.get("/v1/models", headers=dev_hdr)
        assert r_cached.status_code == 200
        model_ids = [m["id"] for m in r_cached.json()["data"]]
        assert model_ids == ["openai/gpt-4o-mini"]
        spy_db_lookup.assert_not_called()
    finally:
        app.state.key_store._lookup_from_db = original_db_lookup

    # 4. Disallowed model returns 403
    r_forbid = await ac.post(
        "/v1/chat/completions",
        headers=dev_hdr,
        json={"model": "gpt-4o", "messages": [{"role": "user", "content": "hi"}]},
    )
    assert r_forbid.status_code == 403
    assert r_forbid.json()["error"]["code"] == "model_not_allowed"

    # 5. Developer key cannot access Control Plane (/admin/v1/*)
    r_dev_admin = await ac.get("/admin/v1/keys", headers=dev_hdr)
    assert r_dev_admin.status_code == 403
    assert r_dev_admin.json()["error"]["code"] == "insufficient_role"

    # 6. Instant revocation: DELETE evicts Redis cache -> next request immediately 401!
    r_revoke = await ac.delete(f"/admin/v1/keys/{dev_key_id}", headers=admin_hdr)
    assert r_revoke.status_code == 200
    assert r_revoke.json()["status"] == "revoked"

    r_after_revoke = await ac.get("/v1/models", headers=dev_hdr)
    assert r_after_revoke.status_code == 401


async def test_key_rotation_grace_window_and_expiry(
    auth_app_env: tuple[FastAPI, AsyncClient, str, uuid.UUID],
) -> None:
    app, ac, super_key, org_a_id = auth_app_env
    admin_hdr = {"Authorization": f"Bearer {super_key}"}

    r_key = await ac.post(
        "/admin/v1/keys",
        headers=admin_hdr,
        json={"org_id": str(org_a_id), "name": "rotatable-svc", "role": "developer"},
    )
    old_key = r_key.json()["api_key"]
    old_key_id = r_key.json()["id"]

    # Warm Redis cache with old key
    assert (await ac.get("/v1/models", headers={"Authorization": f"Bearer {old_key}"})).status_code == 200

    # Rotate with 120s grace period -> BOTH old and new keys work during grace period
    r_rot = await ac.post(
        f"/admin/v1/keys/{old_key_id}/rotate",
        headers=admin_hdr,
        json={"grace_period_seconds": 120},
    )
    assert r_rot.status_code == 200
    new_key = r_rot.json()["new_key"]["api_key"]
    assert new_key != old_key

    assert (await ac.get("/v1/models", headers={"Authorization": f"Bearer {old_key}"})).status_code == 200
    assert (await ac.get("/v1/models", headers={"Authorization": f"Bearer {new_key}"})).status_code == 200

    # Simulate grace period elapsed on old key in DB + invalidate cache -> old key fails, new key works
    async with app.state.db.session_factory() as session:
        rec = await session.get(ApiKey, uuid.UUID(old_key_id))
        assert rec is not None
        rec.expires_at = datetime.now(UTC) - timedelta(seconds=5)
        old_hash = rec.key_hash
        await session.commit()
    await app.state.key_store.invalidate(old_hash)

    assert (await ac.get("/v1/models", headers={"Authorization": f"Bearer {old_key}"})).status_code == 401
    assert (await ac.get("/v1/models", headers={"Authorization": f"Bearer {new_key}"})).status_code == 200


async def test_multi_tenant_rbac_cross_org_isolation_and_privilege_escalation(
    auth_app_env: tuple[FastAPI, AsyncClient, str, uuid.UUID],
) -> None:
    _, ac, super_key, org_a_id = auth_app_env
    super_hdr = {"Authorization": f"Bearer {super_key}"}

    # Create Org B and an org_admin key for Org B
    r_org_b = await ac.post("/admin/v1/orgs", headers=super_hdr, json={"name": "Org Beta"})
    assert r_org_b.status_code == 201
    org_b_id = r_org_b.json()["id"]

    r_org_b_admin = await ac.post(
        "/admin/v1/keys",
        headers=super_hdr,
        json={"org_id": org_b_id, "name": "beta-admin", "role": "org_admin"},
    )
    assert r_org_b_admin.status_code == 201
    org_b_admin_key = r_org_b_admin.json()["api_key"]
    assert org_b_admin_key.startswith("lgw_admin_")
    beta_hdr = {"Authorization": f"Bearer {org_b_admin_key}"}

    # Org B admin can see ONLY Org B
    r_orgs = await ac.get("/admin/v1/orgs", headers=beta_hdr)
    assert r_orgs.status_code == 200
    assert [o["id"] for o in r_orgs.json()] == [org_b_id]

    # Org B admin CANNOT read Org A, create teams in Org A, or mint keys in Org A
    assert (await ac.get(f"/admin/v1/orgs/{org_a_id}", headers=beta_hdr)).status_code == 403
    assert (
        await ac.post(f"/admin/v1/orgs/{org_a_id}/teams", headers=beta_hdr, json={"name": "Hack"})
    ).status_code == 403
    assert (
        await ac.post(
            "/admin/v1/keys",
            headers=beta_hdr,
            json={"org_id": str(org_a_id), "name": "stolen", "role": "developer"},
        )
    ).status_code == 403

    # Org B admin CANNOT escalate privilege to super_admin
    r_esc = await ac.post(
        "/admin/v1/keys",
        headers=beta_hdr,
        json={"org_id": org_b_id, "name": "esc", "role": "super_admin"},
    )
    assert r_esc.status_code == 403
    assert r_esc.json()["error"]["code"] == "privilege_escalation_denied"
