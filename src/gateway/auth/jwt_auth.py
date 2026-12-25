"""PBKDF2 password hashing and HS256 JWT authentication for SaaS Dashboard users."""

from __future__ import annotations

import base64
import hashlib
import hmac
import secrets
import time
from dataclasses import dataclass
from typing import Any

import orjson

from gateway.api.errors import AuthenticationError

_PBKDF2_ITERATIONS = 200_000
_PBKDF2_PREFIX = "pbkdf2_sha256"


def hash_password(password: str) -> str:
    """Hash a plaintext password using PBKDF2-HMAC-SHA256 with a 16-byte random salt."""
    salt = secrets.token_bytes(16)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, _PBKDF2_ITERATIONS)
    salt_b64 = base64.urlsafe_b64encode(salt).decode("ascii")
    dk_b64 = base64.urlsafe_b64encode(dk).decode("ascii")
    return f"{_PBKDF2_PREFIX}${_PBKDF2_ITERATIONS}${salt_b64}${dk_b64}"


def verify_password(password: str, stored_hash: str) -> bool:
    """Verify a plaintext password against a stored PBKDF2 hash in constant time."""
    parts = stored_hash.split("$")
    if len(parts) != 4 or parts[0] != _PBKDF2_PREFIX:
        return False
    try:
        iterations = int(parts[1])
        salt = base64.urlsafe_b64decode(parts[2].encode("ascii"))
        expected = base64.urlsafe_b64decode(parts[3].encode("ascii"))
    except (ValueError, TypeError):
        return False
    computed = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, iterations)
    return hmac.compare_digest(computed, expected)


def _b64url_encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _b64url_decode(segment: str) -> bytes:
    padding = "=" * ((4 - len(segment) % 4) % 4)
    return base64.urlsafe_b64decode((segment + padding).encode("ascii"))


@dataclass(frozen=True)
class JwtClaims:
    """Validated claims extracted from a Dashboard Bearer JWT."""

    user_id: str
    email: str
    name: str
    org_id: str
    role: str
    exp: int


def create_access_token(
    *,
    user_id: str,
    email: str,
    name: str,
    org_id: str,
    role: str,
    secret: str,
    expiry_hours: int = 24,
) -> str:
    """Create an HS256-signed JWT access token for a signed-in SaaS user."""
    now = int(time.time())
    header = {"alg": "HS256", "typ": "JWT"}
    payload = {
        "sub": user_id,
        "email": email,
        "name": name,
        "org_id": org_id,
        "role": role,
        "iat": now,
        "exp": now + max(1, expiry_hours) * 3600,
    }
    header_seg = _b64url_encode(orjson.dumps(header))
    payload_seg = _b64url_encode(orjson.dumps(payload))
    signing_input = f"{header_seg}.{payload_seg}".encode("ascii")
    sig = hmac.new(secret.encode("utf-8"), signing_input, hashlib.sha256).digest()
    return f"{header_seg}.{payload_seg}.{_b64url_encode(sig)}"


def decode_access_token(token: str, secret: str) -> JwtClaims:
    """Verify HS256 signature & expiry and return parsed JwtClaims."""
    segments = token.split(".")
    if len(segments) != 3:
        raise AuthenticationError("Invalid session token format.")

    header_seg, payload_seg, sig_seg = segments
    signing_input = f"{header_seg}.{payload_seg}".encode("ascii")
    expected_sig = hmac.new(secret.encode("utf-8"), signing_input, hashlib.sha256).digest()

    try:
        actual_sig = _b64url_decode(sig_seg)
    except Exception as exc:
        raise AuthenticationError("Malformed session token signature.") from exc

    if not hmac.compare_digest(expected_sig, actual_sig):
        raise AuthenticationError("Invalid session token signature.")

    try:
        header: dict[str, Any] = orjson.loads(_b64url_decode(header_seg))
        payload: dict[str, Any] = orjson.loads(_b64url_decode(payload_seg))
    except Exception as exc:
        raise AuthenticationError("Malformed session token payload.") from exc

    if header.get("alg") != "HS256":
        raise AuthenticationError("Unsupported session token algorithm.")

    exp = int(payload.get("exp", 0))
    if exp <= int(time.time()):
        raise AuthenticationError("Session expired. Please sign in again.")

    user_id = str(payload.get("sub") or "")
    email = str(payload.get("email") or "")
    name = str(payload.get("name") or "")
    org_id = str(payload.get("org_id") or "")
    role = str(payload.get("role") or "org_admin")
    if not user_id or not email or not org_id:
        raise AuthenticationError("Incomplete session token claims.")

    return JwtClaims(
        user_id=user_id,
        email=email,
        name=name,
        org_id=org_id,
        role=role,
        exp=exp,
    )
