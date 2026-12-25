"""Tier-1 Exact Match Cache backed by Redis (< 10 ms P95, strictly org/model/system scoped)."""

from __future__ import annotations

import base64
import zlib
from dataclasses import dataclass

import orjson

from gateway.core.redis_client import RedisManager
from gateway.observability.logging import get_logger
from gateway.providers.base import CanonicalChatResponse

logger = get_logger(__name__)

_EXACT_PREFIX = "lgw:cache:exact:"


@dataclass(frozen=True)
class ExactCacheHit:
    response: CanonicalChatResponse
    provider: str
    upstream_model: str


class ExactCacheStore:
    """Stores compressed canonical chat responses in Redis scoped by org, model & system prompt."""

    def __init__(self, redis: RedisManager, *, default_ttl_seconds: int = 3600) -> None:
        self._redis = redis
        self._default_ttl = default_ttl_seconds

    @staticmethod
    def build_key(org_id: str, model: str, system_prompt_hash: str, request_hash: str) -> str:
        return f"{_EXACT_PREFIX}{org_id}:{model}:{system_prompt_hash}:{request_hash}"

    async def get(
        self,
        *,
        org_id: str,
        model: str,
        system_prompt_hash: str,
        request_hash: str,
    ) -> ExactCacheHit | None:
        client = self._redis.client
        if client is None:
            return None
        key = self.build_key(org_id, model, system_prompt_hash, request_hash)
        try:
            encoded = await client.get(key)
            if not encoded:
                return None
            raw_bytes = zlib.decompress(base64.b64decode(encoded))
            blob = orjson.loads(raw_bytes)
            return ExactCacheHit(
                response=CanonicalChatResponse.model_validate(blob["response"]),
                provider=str(blob["provider"]),
                upstream_model=str(blob["upstream_model"]),
            )
        except Exception as exc:
            logger.warning("exact_cache_get_failed", error=str(exc))
            return None

    async def set(
        self,
        *,
        org_id: str,
        model: str,
        system_prompt_hash: str,
        request_hash: str,
        response: CanonicalChatResponse,
        provider: str,
        upstream_model: str,
        ttl_seconds: int | None = None,
    ) -> None:
        client = self._redis.client
        if client is None:
            return
        key = self.build_key(org_id, model, system_prompt_hash, request_hash)
        payload = {
            "provider": provider,
            "upstream_model": upstream_model,
            "response": response.model_dump(exclude_none=True, mode="json"),
        }
        try:
            compressed = base64.b64encode(zlib.compress(orjson.dumps(payload), level=3)).decode(
                "ascii"
            )
            await client.set(key, compressed, ex=ttl_seconds or self._default_ttl)
        except Exception as exc:
            logger.warning("exact_cache_set_failed", error=str(exc))

    async def invalidate_org(self, org_id: str, *, model: str | None = None) -> int:
        """Delete all exact cache keys for an org (optionally narrowed to a single model)."""
        client = self._redis.client
        if client is None:
            return 0
        pattern = f"{_EXACT_PREFIX}{org_id}:{model}:*" if model else f"{_EXACT_PREFIX}{org_id}:*"
        deleted = 0
        try:
            batch: list[str] = []
            async for key in client.scan_iter(match=pattern, count=200):
                batch.append(str(key))
                if len(batch) >= 200:
                    deleted += int(await client.delete(*batch))
                    batch.clear()
            if batch:
                deleted += int(await client.delete(*batch))
        except Exception as exc:
            logger.warning("exact_cache_invalidate_failed", org_id=org_id, error=str(exc))
        return deleted
