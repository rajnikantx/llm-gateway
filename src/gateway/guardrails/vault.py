"""AES-GCM encrypted ephemeral PII vault (<EMAIL_1>, <US_SSN_1>) with automatic cleanup."""

from __future__ import annotations

import base64
import hashlib
import os
import re

import orjson
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from gateway.core.redis_client import RedisManager
from gateway.observability.logging import get_logger

logger = get_logger(__name__)

_VAULT_PREFIX = "lgw:vault:"
_PLACEHOLDER_RE = re.compile(r"<([A-Z][A-Z0-9_]{1,24}_\d+)>")

_SHORT_TAG_MAP: dict[str, str] = {
    "EMAIL_ADDRESS": "EMAIL",
    "PHONE_NUMBER": "PHONE",
    "US_SSN": "SSN",
    "CREDIT_CARD": "CARD",
    "IP_ADDRESS": "IP",
    "PERSON": "PERSON",
}


class EphemeralPiiVault:
    """Request-scoped reversible PII tokenizer backed by AES-GCM encrypted Redis storage."""

    def __init__(
        self,
        request_id: str,
        encryption_key: str,
        redis: RedisManager | None = None,
        *,
        ttl_seconds: int = 300,
    ) -> None:
        self.request_id = request_id
        self._redis = redis
        self._ttl = ttl_seconds
        key_bytes = hashlib.sha256(encryption_key.encode("utf-8")).digest()
        self._aead = AESGCM(key_bytes)
        self._value_to_token: dict[tuple[str, str], str] = {}
        self._token_to_value: dict[str, str] = {}
        self._counters: dict[str, int] = {}

    @property
    def has_entries(self) -> bool:
        return bool(self._token_to_value)

    @property
    def redis_key(self) -> str:
        return f"{_VAULT_PREFIX}{self.request_id}"

    def tokenize(self, entity_type: str, raw_value: str) -> str:
        """Return deterministic placeholder (<EMAIL_1>) for an entity within this request."""
        tag = _SHORT_TAG_MAP.get(entity_type, entity_type.upper())
        cache_key = (tag, raw_value)
        existing = self._value_to_token.get(cache_key)
        if existing is not None:
            return existing

        idx = self._counters.get(tag, 0) + 1
        self._counters[tag] = idx
        placeholder = f"<{tag}_{idx}>"
        self._value_to_token[cache_key] = placeholder
        self._token_to_value[placeholder] = raw_value
        return placeholder

    def rehydrate(self, text: str) -> str:
        """Substitute any known <ENTITY_N> placeholders back to original values."""
        if not text or not self._token_to_value:
            return text

        def _replace(match: re.Match[str]) -> str:
            token = match.group(0)
            return self._token_to_value.get(token, token)

        return _PLACEHOLDER_RE.sub(_replace, text)

    async def persist(self) -> None:
        """Persist AES-GCM encrypted vault mapping to Redis with short TTL."""
        if not self._token_to_value or self._redis is None or self._redis.client is None:
            return
        try:
            nonce = os.urandom(12)
            plaintext = orjson.dumps(self._token_to_value)
            ciphertext = self._aead.encrypt(nonce, plaintext, self.request_id.encode("utf-8"))
            encoded = base64.b64encode(nonce + ciphertext).decode("ascii")
            await self._redis.client.set(self.redis_key, encoded, ex=self._ttl)
        except Exception as exc:
            logger.warning("pii_vault_persist_failed", request_id=self.request_id, error=str(exc))

    async def destroy(self) -> None:
        """Clear in-memory mappings and delete ephemeral Redis key immediately."""
        self._value_to_token.clear()
        self._token_to_value.clear()
        self._counters.clear()
        if self._redis is not None and self._redis.client is not None:
            try:
                await self._redis.client.delete(self.redis_key)
            except Exception as exc:
                logger.warning("pii_vault_destroy_failed", request_id=self.request_id, error=str(exc))
