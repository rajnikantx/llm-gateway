"""Server-side upstream provider credential resolution with AES-GCM encrypted per-org BYOK."""

from __future__ import annotations

import base64
import hashlib
import os
import time
import uuid
from dataclasses import dataclass
from datetime import datetime
from typing import Literal, Protocol

from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from sqlalchemy import select

from gateway.config import Settings
from gateway.db.models import ProviderCredentialRecord
from gateway.db.session import DatabaseManager
from gateway.observability.logging import get_logger
from gateway.providers.base import ProviderCallError

logger = get_logger(__name__)

SUPPORTED_PROVIDERS: tuple[str, ...] = ("openai", "anthropic", "gemini", "groq", "local")


def _derive_aead(master_key: str) -> AESGCM:
    key_bytes = hashlib.sha256(master_key.encode("utf-8")).digest()
    return AESGCM(key_bytes)


def encrypt_secret(plaintext: str, master_key: str, *, aad: str = "") -> str:
    """Encrypt a secret string with AES-256-GCM and return base64(nonce + ciphertext)."""
    aead = _derive_aead(master_key)
    nonce = os.urandom(12)
    ciphertext = aead.encrypt(nonce, plaintext.encode("utf-8"), aad.encode("utf-8"))
    return base64.b64encode(nonce + ciphertext).decode("ascii")


def decrypt_secret(encoded: str, master_key: str, *, aad: str = "") -> str:
    """Decrypt a base64(nonce + ciphertext) AES-256-GCM payload."""
    raw = base64.b64decode(encoded.encode("ascii"))
    nonce, ciphertext = raw[:12], raw[12:]
    aead = _derive_aead(master_key)
    plaintext = aead.decrypt(nonce, ciphertext, aad.encode("utf-8"))
    return plaintext.decode("utf-8")


def make_key_hint(raw_key: str) -> str:
    """Build a non-sensitive display hint showing only the last 4 characters."""
    cleaned = raw_key.strip()
    if len(cleaned) <= 4:
        return "••••"
    return f"••••{cleaned[-4:]}"


@dataclass(frozen=True)
class ProviderCredential:
    """Resolved upstream endpoint credentials (never exposed to clients)."""

    api_key: str
    base_url: str


@dataclass(frozen=True)
class ProviderKeyStatus:
    """Safe metadata about a provider's configuration status for an organization."""

    provider: str
    configured: bool
    source: Literal["byok", "platform", "none"]
    key_hint: str | None
    base_url: str | None
    default_base_url: str
    updated_at: datetime | None


class CredentialResolver(Protocol):
    """Protocol for resolving upstream provider credentials per organization."""

    def resolve(self, provider: str, *, org_id: str | None = None) -> ProviderCredential: ...

    def is_configured(self, provider: str, *, org_id: str | None = None) -> bool: ...

    async def preload_org(self, org_id: str) -> None: ...


class EnvCredentialResolver:
    """Resolves platform-level upstream provider API keys and base URLs from Settings."""

    def __init__(self, settings: Settings) -> None:
        self._settings = settings

    def default_base_url(self, provider: str) -> str:
        s = self._settings
        urls: dict[str, str] = {
            "openai": s.openai_base_url,
            "anthropic": s.anthropic_base_url,
            "gemini": s.gemini_base_url,
            "groq": s.groq_base_url,
            "local": s.local_llm_base_url,
        }
        if provider not in urls:
            raise ProviderCallError(
                f"Unknown upstream provider '{provider}'.",
                provider=provider,
                status_code=400,
                code="unknown_provider",
                retryable=False,
            )
        return urls[provider].rstrip("/")

    def resolve(self, provider: str, *, org_id: str | None = None) -> ProviderCredential:
        _ = org_id
        s = self._settings
        mapping: dict[str, tuple[str | None, str]] = {
            "openai": (s.openai_api_key, s.openai_base_url),
            "anthropic": (s.anthropic_api_key, s.anthropic_base_url),
            "gemini": (s.gemini_api_key, s.gemini_base_url),
            "groq": (s.groq_api_key, s.groq_base_url),
            "local": (s.local_llm_api_key, s.local_llm_base_url),
        }
        if provider not in mapping:
            raise ProviderCallError(
                f"Unknown upstream provider '{provider}'.",
                provider=provider,
                status_code=400,
                code="unknown_provider",
                retryable=False,
            )

        api_key, base_url = mapping[provider]
        if not api_key:
            raise ProviderCallError(
                f"Provider '{provider}' is not configured. Add your API key under Provider Keys.",
                provider=provider,
                status_code=503,
                code="provider_not_configured",
                retryable=True,
            )
        return ProviderCredential(api_key=api_key, base_url=base_url.rstrip("/"))

    def is_configured(self, provider: str, *, org_id: str | None = None) -> bool:
        try:
            self.resolve(provider, org_id=org_id)
            return True
        except ProviderCallError:
            return False

    async def preload_org(self, org_id: str) -> None:
        _ = org_id


class ByokCredentialResolver:
    """Resolves per-organization encrypted BYOK credentials with platform env fallback.

    Caches decrypted per-org credentials in memory for `cache_ttl_seconds` so the hot
    request path stays synchronous & zero-DB-latency after a single `preload_org(org_id)`.
    """

    def __init__(
        self,
        settings: Settings,
        db: DatabaseManager,
        *,
        cache_ttl_seconds: float = 60.0,
    ) -> None:
        self._settings = settings
        self._db = db
        self._env = EnvCredentialResolver(settings)
        self._ttl = cache_ttl_seconds
        # org_id -> (expires_monotonic, {provider: ProviderCredential})
        self._cache: dict[str, tuple[float, dict[str, ProviderCredential]]] = {}

    def default_base_url(self, provider: str) -> str:
        return self._env.default_base_url(provider)

    def invalidate(self, org_id: str) -> None:
        """Immediately evict cached BYOK credentials for an organization."""
        self._cache.pop(org_id, None)

    async def preload_org(self, org_id: str) -> None:
        """Load and decrypt an organization's active BYOK credentials into the TTL cache."""
        if not org_id or self._db.session_factory is None:
            return
        now = time.monotonic()
        cached = self._cache.get(org_id)
        if cached is not None and cached[0] > now:
            return

        try:
            org_uuid = uuid.UUID(org_id)
        except ValueError:
            return

        creds: dict[str, ProviderCredential] = {}
        try:
            async with self._db.session_factory() as session:
                stmt = select(ProviderCredentialRecord).where(
                    ProviderCredentialRecord.org_id == org_uuid,
                    ProviderCredentialRecord.is_active.is_(True),
                )
                rows = (await session.execute(stmt)).scalars().all()
            for row in rows:
                try:
                    raw_key = decrypt_secret(
                        row.encrypted_api_key,
                        self._settings.vault_encryption_key,
                        aad=f"{org_id}:{row.provider}",
                    )
                    base_url = (
                        row.base_url.strip().rstrip("/")
                        if row.base_url and row.base_url.strip()
                        else self._env.default_base_url(row.provider)
                    )
                    creds[row.provider] = ProviderCredential(api_key=raw_key, base_url=base_url)
                except Exception as exc:
                    logger.warning(
                        "byok_decrypt_failed",
                        org_id=org_id,
                        provider=row.provider,
                        error=str(exc),
                    )
        except Exception as exc:
            logger.warning("byok_preload_failed", org_id=org_id, error=str(exc))
            # Short backoff prevents hammering a degraded DB on every hot-path request
            self._cache[org_id] = (now + min(self._ttl, 5.0), {})
            return

        self._cache[org_id] = (now + self._ttl, creds)

    def resolve(self, provider: str, *, org_id: str | None = None) -> ProviderCredential:
        if provider not in SUPPORTED_PROVIDERS:
            raise ProviderCallError(
                f"Unknown upstream provider '{provider}'.",
                provider=provider,
                status_code=400,
                code="unknown_provider",
                retryable=False,
            )
        if org_id:
            cached = self._cache.get(org_id)
            if cached is not None and cached[0] > time.monotonic():
                byok = cached[1].get(provider)
                if byok is not None:
                    return byok
        return self._env.resolve(provider, org_id=org_id)

    def is_configured(self, provider: str, *, org_id: str | None = None) -> bool:
        try:
            self.resolve(provider, org_id=org_id)
            return True
        except ProviderCallError:
            return False

    async def list_status(self, org_id: str) -> list[ProviderKeyStatus]:
        """Return safe BYOK + platform fallback configuration status for all providers."""
        byok_rows: dict[str, ProviderCredentialRecord] = {}
        if self._db.session_factory is not None:
            try:
                org_uuid = uuid.UUID(org_id)
                async with self._db.session_factory() as session:
                    stmt = select(ProviderCredentialRecord).where(
                        ProviderCredentialRecord.org_id == org_uuid,
                        ProviderCredentialRecord.is_active.is_(True),
                    )
                    for row in (await session.execute(stmt)).scalars().all():
                        byok_rows[row.provider] = row
            except ValueError:
                pass

        statuses: list[ProviderKeyStatus] = []
        for provider in SUPPORTED_PROVIDERS:
            default_url = self._env.default_base_url(provider)
            existing_row = byok_rows.get(provider)
            if existing_row is not None:
                statuses.append(
                    ProviderKeyStatus(
                        provider=provider,
                        configured=True,
                        source="byok",
                        key_hint=existing_row.key_hint,
                        base_url=existing_row.base_url,
                        default_base_url=default_url,
                        updated_at=existing_row.updated_at,
                    )
                )
            elif self._env.is_configured(provider):
                statuses.append(
                    ProviderKeyStatus(
                        provider=provider,
                        configured=True,
                        source="platform",
                        key_hint=None,
                        base_url=None,
                        default_base_url=default_url,
                        updated_at=None,
                    )
                )
            else:
                statuses.append(
                    ProviderKeyStatus(
                        provider=provider,
                        configured=False,
                        source="none",
                        key_hint=None,
                        base_url=None,
                        default_base_url=default_url,
                        updated_at=None,
                    )
                )
        return statuses
