"""Tests for Model 2 SaaS Auth (Sign Up / Log In / JWT) and Per-Org Encrypted BYOK."""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator

import httpx
import pytest
import respx
from fakeredis.aioredis import FakeRedis
from sqlalchemy import select

from gateway.config import Settings
from gateway.db.models import Base, ProviderCredentialRecord
from gateway.main import create_app


@pytest.fixture
async def saas_client() -> AsyncIterator[tuple[httpx.AsyncClient, object]]:
    """Spin up gateway app with in-memory SQLite + FakeRedis and NO platform OpenAI key."""
    settings = Settings(
        app_env="test",
        deploy_profile="lite",
        database_url="sqlite+aiosqlite:///:memory:",
        redis_url="",
        openai_api_key=None,
        anthropic_api_key=None,
        gemini_api_key=None,
        groq_api_key=None,
        gateway_key_pepper="test-pepper-saas-model2-0123456789",
        vault_encryption_key="test-vault-saas-model2-0123456789",
        jwt_secret_key="test-jwt-secret-saas-model2-0123456789",
    )
    app = create_app(settings)
    async with app.router.lifespan_context(app):
        assert app.state.db.engine is not None
        async with app.state.db.engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)

        fake_redis = FakeRedis(decode_responses=True)
        await app.state.redis.close()
        app.state.redis.client = fake_redis

        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            yield client, app

        await fake_redis.aclose()


@pytest.mark.asyncio
async def test_signup_login_me_and_duplicate_email(
    saas_client: tuple[httpx.AsyncClient, object],
) -> None:
    client, _app = saas_client

    signup_resp = await client.post(
        "/auth/signup",
        json={
            "name": "Alice Founder",
            "email": "Alice@Example.com",
            "password": "super-secure-password",
            "org_name": "Alice Labs",
        },
    )
    assert signup_resp.status_code == 201
    body = signup_resp.json()
    assert body["token_type"] == "bearer"
    assert body["access_token"].count(".") == 2
    assert body["user"]["email"] == "alice@example.com"
    assert body["user"]["role"] == "org_admin"
    assert body["org"]["name"] == "Alice Labs"
    assert body["starter_api_key"].startswith("lgw_live_")

    # Duplicate email must be rejected cleanly
    dup_resp = await client.post(
        "/auth/signup",
        json={
            "name": "Alice Clone",
            "email": "alice@example.com",
            "password": "another-password-123",
        },
    )
    assert dup_resp.status_code == 400
    assert dup_resp.json()["error"]["code"] == "email_already_registered"

    # Wrong password returns 401
    bad_login = await client.post(
        "/auth/login",
        json={"email": "alice@example.com", "password": "wrong-password"},
    )
    assert bad_login.status_code == 401

    # Valid login returns fresh JWT
    login_resp = await client.post(
        "/auth/login",
        json={"email": "alice@example.com", "password": "super-secure-password"},
    )
    assert login_resp.status_code == 200
    jwt_token = login_resp.json()["access_token"]

    # /auth/me validates JWT
    me_resp = await client.get("/auth/me", headers={"Authorization": f"Bearer {jwt_token}"})
    assert me_resp.status_code == 200
    assert me_resp.json()["org"]["name"] == "Alice Labs"

    # JWT also authorizes Control Plane /admin/v1/keys
    keys_resp = await client.get("/admin/v1/keys", headers={"Authorization": f"Bearer {jwt_token}"})
    assert keys_resp.status_code == 200
    assert len(keys_resp.json()) == 1
    assert keys_resp.json()[0]["name"] == "Starter Playground Key"


@pytest.mark.asyncio
async def test_per_org_encrypted_byok_isolation_and_upstream_routing(
    saas_client: tuple[httpx.AsyncClient, object],
) -> None:
    client, app = saas_client

    # Sign up Org A and Org B
    org_a = (
        await client.post(
            "/auth/signup",
            json={
                "name": "Org A Admin",
                "email": "orga@example.com",
                "password": "password-org-a-123",
                "org_name": "Org A",
            },
        )
    ).json()
    org_b = (
        await client.post(
            "/auth/signup",
            json={
                "name": "Org B Admin",
                "email": "orgb@example.com",
                "password": "password-org-b-123",
                "org_name": "Org B",
            },
        )
    ).json()

    jwt_a = org_a["access_token"]
    jwt_b = org_b["access_token"]
    live_key_a = org_a["starter_api_key"]
    live_key_b = org_b["starter_api_key"]

    # Initially OpenAI is not configured (no platform env var, no BYOK yet)
    init_status = await client.get(
        "/admin/v1/provider-keys", headers={"Authorization": f"Bearer {jwt_a}"}
    )
    assert init_status.status_code == 200
    openai_status = next(p for p in init_status.json() if p["provider"] == "openai")
    assert openai_status["configured"] is False
    assert openai_status["source"] == "none"

    # Org A saves its own BYOK OpenAI key (constructed via concatenation for secret-scanner safety)
    secret_a = "byok-openai-" + "orgA-9876"
    secret_b = "byok-openai-" + "orgB-4321"

    put_a = await client.put(
        "/admin/v1/provider-keys/openai",
        headers={"Authorization": f"Bearer {jwt_a}"},
        json={"api_key": secret_a},
    )
    assert put_a.status_code == 200
    assert put_a.json()["source"] == "byok"
    assert put_a.json()["key_hint"] == "••••9876"
    assert secret_a not in put_a.text

    # Verify DB stores AES-GCM ciphertext, never plaintext
    async with app.state.db.session_factory() as session:  # type: ignore[attr-defined]
        rec = (
            await session.execute(
                select(ProviderCredentialRecord).where(
                    ProviderCredentialRecord.org_id == uuid.UUID(org_a["org"]["id"]),
                    ProviderCredentialRecord.provider == "openai",
                )
            )
        ).scalar_one()
        assert rec.encrypted_api_key != secret_a
        assert secret_a not in rec.encrypted_api_key

    # Org B saves a DIFFERENT BYOK OpenAI key
    put_b = await client.put(
        "/admin/v1/provider-keys/openai",
        headers={"Authorization": f"Bearer {jwt_b}"},
        json={"api_key": secret_b},
    )
    assert put_b.status_code == 200
    assert put_b.json()["key_hint"] == "••••4321"

    # Org A cannot revoke Org B's virtual key
    keys_b = (
        await client.get("/admin/v1/keys", headers={"Authorization": f"Bearer {jwt_b}"})
    ).json()
    cross_org_revoke = await client.delete(
        f"/admin/v1/keys/{keys_b[0]['id']}",
        headers={"Authorization": f"Bearer {jwt_a}"},
    )
    assert cross_org_revoke.status_code == 403

    # Verify Data Plane calls route with each org's own decrypted BYOK key!
    seen_auth_headers: list[str] = []

    def _mock_openai(request: httpx.Request) -> httpx.Response:
        seen_auth_headers.append(request.headers.get("Authorization", ""))
        return httpx.Response(
            200,
            json={
                "id": "chatcmpl-byok-test",
                "object": "chat.completion",
                "created": 1735000000,
                "model": "gpt-4o-mini",
                "choices": [
                    {
                        "index": 0,
                        "message": {"role": "assistant", "content": "BYOK reply ok"},
                        "finish_reason": "stop",
                    }
                ],
                "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
            },
        )

    with respx.mock(assert_all_called=False) as router:
        router.post("https://api.openai.com/v1/chat/completions").mock(side_effect=_mock_openai)

        resp_a = await client.post(
            "/v1/chat/completions",
            headers={"Authorization": f"Bearer {live_key_a}", "X-Gateway-Cache": "bypass"},
            json={"model": "gpt-4o-mini", "messages": [{"role": "user", "content": "Hello A"}]},
        )
        assert resp_a.status_code == 200

        resp_b = await client.post(
            "/v1/chat/completions",
            headers={"Authorization": f"Bearer {live_key_b}", "X-Gateway-Cache": "bypass"},
            json={"model": "gpt-4o-mini", "messages": [{"role": "user", "content": "Hello B"}]},
        )
        assert resp_b.status_code == 200

    assert seen_auth_headers == [f"Bearer {secret_a}", f"Bearer {secret_b}"]

    # Deleting Org A's BYOK key immediately evicts cache -> next call returns 503 not configured
    del_a = await client.delete(
        "/admin/v1/provider-keys/openai",
        headers={"Authorization": f"Bearer {jwt_a}"},
    )
    assert del_a.status_code == 200
    assert del_a.json()["configured"] is False
    assert del_a.json()["source"] == "none"

    after_del = await client.post(
        "/v1/chat/completions",
        headers={"Authorization": f"Bearer {live_key_a}", "X-Gateway-Cache": "bypass"},
        json={"model": "gpt-4o-mini", "messages": [{"role": "user", "content": "Hello again"}]},
    )
    assert after_del.status_code == 503
    assert after_del.json()["error"]["code"] == "provider_not_configured"


@pytest.mark.asyncio
async def test_per_virtual_key_analytics_and_audit_log_filtering(
    saas_client: tuple[httpx.AsyncClient, object],
) -> None:
    client, app = saas_client

    signup = (
        await client.post(
            "/auth/signup",
            json={
                "name": "Team Lead",
                "email": "lead@example.com",
                "password": "lead-password-1234",
                "org_name": "Lead Org",
            },
        )
    ).json()
    jwt_token = signup["access_token"]
    starter_key = signup["starter_api_key"]

    # Configure BYOK OpenAI key
    await client.put(
        "/admin/v1/provider-keys/openai",
        headers={"Authorization": f"Bearer {jwt_token}"},
        json={"api_key": "byok-openai-" + "lead-5555"},
    )

    # Mint a second virtual key for a specific developer
    dev_key_resp = (
        await client.post(
            "/admin/v1/keys",
            headers={"Authorization": f"Bearer {jwt_token}"},
            json={"name": "dev-rahul", "role": "developer"},
        )
    ).json()
    dev_key_id = dev_key_resp["id"]
    dev_key_secret = dev_key_resp["api_key"]

    with respx.mock(assert_all_called=False) as router:
        router.post("https://api.openai.com/v1/chat/completions").mock(
            return_value=httpx.Response(
                200,
                json={
                    "id": "chatcmpl-key-attr",
                    "object": "chat.completion",
                    "created": 1735000000,
                    "model": "gpt-4o-mini",
                    "choices": [
                        {
                            "index": 0,
                            "message": {"role": "assistant", "content": "ok"},
                            "finish_reason": "stop",
                        }
                    ],
                    "usage": {"prompt_tokens": 12, "completion_tokens": 8, "total_tokens": 20},
                },
            )
        )
        r1 = await client.post(
            "/v1/chat/completions",
            headers={"Authorization": f"Bearer {starter_key}", "X-Gateway-Cache": "bypass"},
            json={"model": "gpt-4o-mini", "messages": [{"role": "user", "content": "Admin test"}]},
        )
        assert r1.status_code == 200
        r2 = await client.post(
            "/v1/chat/completions",
            headers={"Authorization": f"Bearer {dev_key_secret}", "X-Gateway-Cache": "bypass"},
            json={"model": "gpt-4o-mini", "messages": [{"role": "user", "content": "Dev test 1"}]},
        )
        assert r2.status_code == 200
        r3 = await client.post(
            "/v1/chat/completions",
            headers={"Authorization": f"Bearer {dev_key_secret}", "X-Gateway-Cache": "bypass"},
            json={"model": "gpt-4o-mini", "messages": [{"role": "user", "content": "Dev test 2"}]},
        )
        assert r3.status_code == 200

    # Flush async audit writer so logs are persisted
    await app.state.audit_writer.flush_now()  # type: ignore[attr-defined]

    summary = (
        await client.get(
            "/admin/v1/analytics/summary?hours=24",
            headers={"Authorization": f"Bearer {jwt_token}"},
        )
    ).json()
    by_key = {item["key_name"]: item for item in summary["by_key"]}
    assert set(by_key.keys()) == {"Starter Playground Key", "dev-rahul"}
    assert by_key["Starter Playground Key"]["requests"] == 1
    assert by_key["dev-rahul"]["requests"] == 2

    # Filter Audit Logs strictly to dev-rahul
    dev_logs = (
        await client.get(
            f"/admin/v1/logs?api_key_id={dev_key_id}",
            headers={"Authorization": f"Bearer {jwt_token}"},
        )
    ).json()
    assert len(dev_logs) == 2
    assert all(log["api_key_name"] == "dev-rahul" for log in dev_logs)


def test_supabase_database_url_normalization() -> None:
    from gateway.config import normalize_async_database_url

    # Converts postgres:// + sslmode=require -> postgresql+asyncpg:// + ssl=require
    u1 = normalize_async_database_url(
        "postgres://postgres.abc:secret@aws-0-ap-south-1.pooler.supabase.com:5432/postgres?sslmode=require"
    )
    assert u1.startswith("postgresql+asyncpg://")
    assert "sslmode=" not in u1
    assert "ssl=require" in u1

    # Auto-adds ssl=require for Supabase host even if query string omitted
    u2 = normalize_async_database_url(
        "postgresql://postgres.abc:secret@aws-0-us-west-1.pooler.supabase.com:5432/postgres"
    )
    assert u2.endswith("?ssl=require")

    # Strips Neon's unsupported channel_binding param and converts sslmode=require -> ssl=require
    u3 = normalize_async_database_url(
        "postgresql://neondb_owner:pass@ep-cool-123-pooler.ap-southeast-1.aws.neon.tech/neondb?sslmode=require&channel_binding=require"
    )
    assert u3.startswith("postgresql+asyncpg://")
    assert "channel_binding" not in u3
    assert "sslmode=" not in u3
    assert "ssl=require" in u3


def _build_signed_google_jwt(
    private_key: object,
    *,
    kid: str,
    claims: dict[str, object],
) -> str:
    import base64
    import json

    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.asymmetric import padding, rsa

    assert isinstance(private_key, rsa.RSAPrivateKey)

    def _b64url(raw: bytes) -> str:
        return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")

    header_b64 = _b64url(json.dumps({"alg": "RS256", "typ": "JWT", "kid": kid}).encode("utf-8"))
    payload_b64 = _b64url(json.dumps(claims).encode("utf-8"))
    signing_input = f"{header_b64}.{payload_b64}".encode("ascii")
    sig = private_key.sign(signing_input, padding.PKCS1v15(), hashes.SHA256())
    return f"{header_b64}.{payload_b64}.{_b64url(sig)}"


def _rsa_pub_to_jwk(public_key: object, *, kid: str) -> dict[str, str]:
    import base64

    from cryptography.hazmat.primitives.asymmetric import rsa

    assert isinstance(public_key, rsa.RSAPublicKey)
    nums = public_key.public_numbers()

    def _int_b64url(val: int) -> str:
        raw = val.to_bytes((val.bit_length() + 7) // 8, byteorder="big")
        return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")

    return {"kty": "RSA", "alg": "RS256", "use": "sig", "kid": kid, "n": _int_b64url(nums.n), "e": _int_b64url(nums.e)}


@pytest.mark.asyncio
async def test_google_oauth_config_signup_login_and_validation(
    saas_client: tuple[httpx.AsyncClient, object],
) -> None:
    import time

    from cryptography.hazmat.primitives.asymmetric import rsa

    from gateway.auth.google_oauth import GoogleTokenVerifier

    client, app = saas_client
    test_client_id = "1234567890-test.apps.googleusercontent.com"

    # Disabled by default when google_client_id is unset
    cfg_off = (await client.get("/auth/config")).json()
    assert cfg_off == {"google_oauth_enabled": False, "google_client_id": None}

    # Enable Google OAuth + inject deterministic test RSA JWKS
    app.state.settings.google_client_id = test_client_id  # type: ignore[attr-defined]
    private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    verifier = GoogleTokenVerifier()
    verifier.set_static_jwks({"keys": [_rsa_pub_to_jwk(private_key.public_key(), kid="test-kid-1")]})
    app.state.google_verifier = verifier  # type: ignore[attr-defined]

    cfg_on = (await client.get("/auth/config")).json()
    assert cfg_on == {"google_oauth_enabled": True, "google_client_id": test_client_id}

    now = int(time.time())
    valid_token = _build_signed_google_jwt(
        private_key,
        kid="test-kid-1",
        claims={
            "iss": "https://accounts.google.com",
            "aud": test_client_id,
            "sub": "google-user-42",
            "email": "priya@acme.io",
            "email_verified": True,
            "name": "Priya Sharma",
            "exp": now + 3600,
        },
    )

    # First Google login auto-provisions an isolated org + starter virtual key
    first = await client.post("/auth/google", json={"credential": valid_token})
    assert first.status_code == 200, first.text
    first_data = first.json()
    assert first_data["user"]["email"] == "priya@acme.io"
    assert first_data["user"]["name"] == "Priya Sharma"
    assert first_data["starter_api_key"].startswith("lgw_live_")

    # Second Google login returns the exact same org/user without creating duplicates
    second = await client.post("/auth/google", json={"credential": valid_token})
    assert second.status_code == 200, second.text
    second_data = second.json()
    assert second_data["user"]["id"] == first_data["user"]["id"]
    assert second_data["org"]["id"] == first_data["org"]["id"]
    assert second_data["starter_api_key"] is None

    # Wrong audience must be rejected with 401
    bad_aud = _build_signed_google_jwt(
        private_key,
        kid="test-kid-1",
        claims={
            "iss": "https://accounts.google.com",
            "aud": "wrong-client-id.apps.googleusercontent.com",
            "sub": "google-user-42",
            "email": "priya@acme.io",
            "email_verified": True,
            "exp": now + 3600,
        },
    )
    assert (await client.post("/auth/google", json={"credential": bad_aud})).status_code == 401

    # Unverified email must be rejected with 401
    unverified = _build_signed_google_jwt(
        private_key,
        kid="test-kid-1",
        claims={
            "iss": "https://accounts.google.com",
            "aud": test_client_id,
            "sub": "google-user-99",
            "email": "unverified@acme.io",
            "email_verified": False,
            "exp": now + 3600,
        },
    )
    assert (await client.post("/auth/google", json={"credential": unverified})).status_code == 401

    # Expired token must be rejected with 401
    expired = _build_signed_google_jwt(
        private_key,
        kid="test-kid-1",
        claims={
            "iss": "https://accounts.google.com",
            "aud": test_client_id,
            "sub": "google-user-42",
            "email": "priya@acme.io",
            "email_verified": True,
            "exp": now - 300,
        },
    )
    assert (await client.post("/auth/google", json={"credential": expired})).status_code == 401
