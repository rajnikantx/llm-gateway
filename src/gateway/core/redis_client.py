"""Async Redis connection pool manager."""

from __future__ import annotations

from redis.asyncio import Redis

from gateway.config import Settings


class RedisManager:
    """Manages an async Redis client backed by a shared connection pool."""

    def __init__(self, settings: Settings) -> None:
        self._settings = settings
        self.client: Redis | None = None

    def init(self) -> None:
        """Initialize the async Redis client."""
        if not self._settings.redis_url:
            self.client = None
            return
        self.client = Redis.from_url(
            self._settings.redis_url,
            encoding="utf-8",
            decode_responses=True,
            socket_connect_timeout=2.0,
            socket_timeout=2.0,
            health_check_interval=30,
        )

    async def close(self) -> None:
        """Close the Redis connection pool cleanly."""
        if self.client is not None:
            await self.client.aclose()
            self.client = None

    async def ping(self) -> tuple[bool, str | None]:
        """Verify Redis connectivity."""
        if self.client is None:
            return False, "redis client not initialized"
        try:
            await self.client.ping()
            return True, None
        except Exception as exc:
            return False, str(exc)
