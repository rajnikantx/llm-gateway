"""O(1) Redis-cached virtual API key lookup with PostgreSQL fallback and instant invalidation."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import cast

from sqlalchemy import select
from sqlalchemy.orm import selectinload

from gateway.auth.crypto import hash_virtual_key
from gateway.config import Settings
from gateway.core.context import RoleType, TenantContext
from gateway.core.redis_client import RedisManager
from gateway.db.models import ApiKey
from gateway.db.session import DatabaseManager
from gateway.observability.logging import get_logger

logger = get_logger(__name__)

_KEY_CACHE_PREFIX = "lgw:key:"


def _cache_key(key_hash: str) -> str:
    return f"{_KEY_CACHE_PREFIX}{key_hash}"


class ApiKeyStore:
    """Resolves virtual API keys via Redis O(1) lookup with PostgreSQL read-through."""

    def __init__(
        self,
        settings: Settings,
        db: DatabaseManager,
        redis: RedisManager,
    ) -> None:
        self._settings = settings
        self._db = db
        self._redis = redis

    async def lookup(self, raw_key: str) -> TenantContext | None:
        """Resolve a raw virtual key to an active, unexpired TenantContext."""
        if not raw_key or not (
            raw_key.startswith("lgw_live_") or raw_key.startswith("lgw_admin_")
        ):
            return None

        key_hash = hash_virtual_key(raw_key, self._settings.gateway_key_pepper)
        redis_key = _cache_key(key_hash)
        now = datetime.now(UTC)

        # 1. Fast path: Redis O(1) lookup
        if self._redis.client is not None:
            try:
                cached = await self._redis.client.get(redis_key)
                if cached:
                    ctx = TenantContext.model_validate_json(cached)
                    if ctx.is_expired(now):
                        await self.invalidate(key_hash)
                        return None
                    return ctx
            except Exception as exc:
                logger.warning("redis_key_lookup_failed_falling_back_to_db", error=str(exc))

        # 2. Fallback: PostgreSQL read-through
        db_ctx = await self._lookup_from_db(key_hash, now)
        if db_ctx is None:
            return None

        # 3. Populate Redis cache bounded by key expiry
        ttl = self._compute_cache_ttl(db_ctx, now)
        if ttl > 0 and self._redis.client is not None:
            try:
                await self._redis.client.set(redis_key, db_ctx.model_dump_json(), ex=ttl)
            except Exception as exc:
                logger.warning("redis_key_cache_write_failed", error=str(exc))

        return db_ctx

    async def invalidate(self, key_hash: str) -> None:
        """Immediately evict a key hash from Redis (on revoke, rotate, or policy update)."""
        if self._redis.client is None:
            return
        try:
            await self._redis.client.delete(_cache_key(key_hash))
        except Exception as exc:
            logger.warning("redis_key_invalidate_failed", error=str(exc))

    async def _lookup_from_db(self, key_hash: str, now: datetime) -> TenantContext | None:
        if self._db.session_factory is None:
            return None

        async with self._db.session_factory() as session:
            stmt = (
                select(ApiKey)
                .options(selectinload(ApiKey.organization), selectinload(ApiKey.team))
                .where(ApiKey.key_hash == key_hash)
            )
            result = await session.execute(stmt)
            record = result.scalar_one_or_none()

        if record is None or not record.is_active or record.revoked_at is not None:
            return None

        expires_at = record.expires_at
        if expires_at is not None:
            if expires_at.tzinfo is None:
                expires_at = expires_at.replace(tzinfo=UTC)
            if now >= expires_at:
                return None

        org = record.organization
        team = record.team

        return TenantContext(
            key_id=str(record.id),
            org_id=str(record.org_id),
            team_id=str(record.team_id) if record.team_id else None,
            key_name=record.name,
            key_prefix=record.key_prefix,
            role=cast(RoleType, record.role),
            scopes=tuple(record.scopes or ()),
            allowed_models=tuple(record.allowed_models)
            if record.allowed_models is not None
            else None,
            rpm_limit=record.rpm_limit,
            tpm_limit=record.tpm_limit,
            daily_budget_usd=record.daily_budget_usd,
            monthly_budget_usd=record.monthly_budget_usd,
            org_daily_budget_usd=org.daily_budget_usd if org else None,
            org_monthly_budget_usd=org.monthly_budget_usd if org else None,
            team_daily_budget_usd=team.daily_budget_usd if team else None,
            team_monthly_budget_usd=team.monthly_budget_usd if team else None,
            guardrail_policy_id=(
                str(record.guardrail_policy_id)
                if record.guardrail_policy_id
                else (str(team.default_guardrail_policy_id) if team and team.default_guardrail_policy_id else None)
            ),
            routing_policy_id=(
                str(record.routing_policy_id)
                if record.routing_policy_id
                else (str(team.default_routing_policy_id) if team and team.default_routing_policy_id else None)
            ),
            billing_tag=record.billing_tag,
            expires_at=expires_at,
        )

    def _compute_cache_ttl(self, ctx: TenantContext, now: datetime) -> int:
        default_ttl = self._settings.api_key_cache_ttl_seconds
        if ctx.expires_at is None:
            return default_ttl
        remaining = int((ctx.expires_at - now).total_seconds())
        return max(0, min(default_ttl, remaining))
