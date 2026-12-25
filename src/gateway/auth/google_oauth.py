"""Cryptographic verification of Google Identity Services (OIDC) ID tokens via JWKS."""

from __future__ import annotations

import base64
import json
import time
from dataclasses import dataclass
from typing import Any

import httpx
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding, rsa

from gateway.api.errors import AuthenticationError

GOOGLE_JWKS_URL = "https://www.googleapis.com/oauth2/v3/certs"
GOOGLE_ISSUERS = frozenset({"https://accounts.google.com", "accounts.google.com"})
_JWKS_CACHE_TTL_SECONDS = 3600.0
_CLOCK_SKEW_SECONDS = 60


@dataclass(frozen=True, slots=True)
class GoogleIdentity:
    """Verified Google account identity extracted from a signed OIDC ID token."""

    sub: str
    email: str
    name: str
    email_verified: bool
    picture: str | None = None


def _b64url_decode(segment: str) -> bytes:
    pad = "=" * ((4 - len(segment) % 4) % 4)
    return base64.urlsafe_b64decode((segment + pad).encode("ascii"))


def _rsa_public_key_from_jwk(jwk: dict[str, Any]) -> rsa.RSAPublicKey:
    n_bytes = _b64url_decode(str(jwk["n"]))
    e_bytes = _b64url_decode(str(jwk["e"]))
    public_numbers = rsa.RSAPublicNumbers(
        e=int.from_bytes(e_bytes, byteorder="big"),
        n=int.from_bytes(n_bytes, byteorder="big"),
    )
    return public_numbers.public_key()


class GoogleTokenVerifier:
    """Verifies RS256 Google OIDC ID tokens using Google's cached JWKS public keys."""

    def __init__(self, jwks_url: str = GOOGLE_JWKS_URL, timeout_seconds: float = 10.0) -> None:
        self._jwks_url = jwks_url
        self._timeout_seconds = timeout_seconds
        self._keys_by_kid: dict[str, rsa.RSAPublicKey] = {}
        self._fetched_at: float = 0.0

    def set_static_jwks(self, jwks: dict[str, Any]) -> None:
        """Load JWKS keys directly (primarily for deterministic offline unit tests)."""
        parsed: dict[str, rsa.RSAPublicKey] = {}
        for item in jwks.get("keys", []):
            if item.get("kty") == "RSA" and "kid" in item and "n" in item and "e" in item:
                parsed[str(item["kid"])] = _rsa_public_key_from_jwk(item)
        self._keys_by_kid = parsed
        self._fetched_at = time.monotonic()

    async def _fetch_jwks(self) -> None:
        try:
            async with httpx.AsyncClient(timeout=self._timeout_seconds) as client:
                resp = await client.get(self._jwks_url)
                resp.raise_for_status()
                payload = resp.json()
        except Exception as exc:
            raise AuthenticationError(
                "Unable to fetch Google OAuth signing keys right now. Please try again."
            ) from exc

        if not isinstance(payload, dict) or not isinstance(payload.get("keys"), list):
            raise AuthenticationError("Received invalid Google JWKS key set.")
        self.set_static_jwks(payload)

    async def _resolve_public_key(self, kid: str) -> rsa.RSAPublicKey:
        now = time.monotonic()
        stale = (now - self._fetched_at) > _JWKS_CACHE_TTL_SECONDS
        if not self._keys_by_kid or stale or kid not in self._keys_by_kid:
            await self._fetch_jwks()
        key = self._keys_by_kid.get(kid)
        if key is None:
            raise AuthenticationError("Unknown Google signing key ID.")
        return key

    async def verify_id_token(self, id_token: str, *, expected_client_id: str) -> GoogleIdentity:
        """Verify signature, issuer, audience, expiry, and email verification of a Google ID token."""
        parts = id_token.strip().split(".")
        if len(parts) != 3:
            raise AuthenticationError("Malformed Google ID token.")

        header_b64, payload_b64, sig_b64 = parts
        try:
            header = json.loads(_b64url_decode(header_b64))
            claims = json.loads(_b64url_decode(payload_b64))
            signature = _b64url_decode(sig_b64)
        except Exception as exc:
            raise AuthenticationError("Corrupt Google ID token encoding.") from exc

        if not isinstance(header, dict) or not isinstance(claims, dict):
            raise AuthenticationError("Invalid Google ID token structure.")

        if header.get("alg") != "RS256":
            raise AuthenticationError("Unsupported Google ID token signature algorithm.")

        kid = header.get("kid")
        if not isinstance(kid, str) or not kid:
            raise AuthenticationError("Google ID token missing key ID.")

        public_key = await self._resolve_public_key(kid)
        signing_input = f"{header_b64}.{payload_b64}".encode("ascii")
        try:
            public_key.verify(
                signature,
                signing_input,
                padding.PKCS1v15(),
                hashes.SHA256(),
            )
        except InvalidSignature as exc:
            raise AuthenticationError("Invalid Google ID token signature.") from exc

        iss = claims.get("iss")
        if iss not in GOOGLE_ISSUERS:
            raise AuthenticationError("Invalid Google ID token issuer.")

        aud = claims.get("aud")
        if aud != expected_client_id:
            raise AuthenticationError("Google ID token audience does not match this application.")

        exp = claims.get("exp")
        if not isinstance(exp, int | float) or int(exp) < int(time.time()) - _CLOCK_SKEW_SECONDS:
            raise AuthenticationError("Google ID token has expired. Please sign in again.")

        email_verified = claims.get("email_verified")
        if email_verified is not True:
            raise AuthenticationError("Google account email address must be verified.")

        email = str(claims.get("email") or "").strip().lower()
        sub = str(claims.get("sub") or "").strip()
        if not email or "@" not in email or not sub:
            raise AuthenticationError("Google ID token missing required email or subject.")

        raw_name = str(claims.get("name") or "").strip()
        display_name = raw_name or email.split("@", 1)[0]
        picture = str(claims["picture"]) if claims.get("picture") else None

        return GoogleIdentity(
            sub=sub,
            email=email,
            name=display_name[:120],
            email_verified=True,
            picture=picture,
        )
