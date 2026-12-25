"""Tier-2 Semantic Cache backed by PostgreSQL pgvector HNSW (< 35 ms P95, single-turn only)."""

from __future__ import annotations

import math
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import delete, select, text, update

from gateway.db.models import SemanticCacheEntry
from gateway.db.session import DatabaseManager
from gateway.observability.logging import get_logger
from gateway.providers.base import CanonicalChatResponse

logger = get_logger(__name__)

EmbedFn = Callable[[str], Awaitable[list[float] | None]]


@dataclass(frozen=True)
class SemanticCacheHit:
    entry_id: uuid.UUID
    response: CanonicalChatResponse
    provider: str
    upstream_model: str
    similarity: float


def cosine_similarity(a: list[float], b: list[float]) -> float:
    """Compute cosine similarity between two equal-length float vectors."""
    if not a or len(a) != len(b):
        return 0.0
    dot = sum(x * y for x, y in zip(a, b, strict=True))
    norm_a = math.sqrt(sum(x * x for x in a))
    norm_b = math.sqrt(sum(y * y for y in b))
    if norm_a == 0.0 or norm_b == 0.0:
        return 0.0
    return dot / (norm_a * norm_b)


class SemanticCacheStore:
    """Tenant-scoped pgvector HNSW semantic cache with >= 0.96 cosine similarity matching."""

    def __init__(
        self,
        db: DatabaseManager,
        embed_fn: EmbedFn,
        *,
        similarity_threshold: float = 0.96,
        default_ttl_seconds: int = 86400,
    ) -> None:
        self._db = db
        self._embed_fn = embed_fn
        self._similarity_threshold = similarity_threshold
        self._default_ttl = default_ttl_seconds

    def set_embed_fn(self, embed_fn: EmbedFn) -> None:
        """Override the embedding function (useful for API fallback or deterministic tests)."""
        self._embed_fn = embed_fn

    async def lookup(
        self,
        *,
        org_id: str,
        model: str,
        system_prompt_hash: str,
        prompt_text: str,
        similarity_threshold: float | None = None,
    ) -> SemanticCacheHit | None:
        if self._db.session_factory is None or self._db.engine is None:
            return None

        vector = await self._embed_fn(prompt_text)
        if not vector:
            return None

        threshold = similarity_threshold if similarity_threshold is not None else self._similarity_threshold
        org_uuid = uuid.UUID(org_id)
        now = datetime.now(UTC)

        try:
            dialect = self._db.engine.dialect.name
            if dialect == "postgresql":
                return await self._lookup_pgvector(
                    org_uuid=org_uuid,
                    model=model,
                    system_prompt_hash=system_prompt_hash,
                    vector=vector,
                    threshold=threshold,
                )
            return await self._lookup_sqlite_fallback(
                org_uuid=org_uuid,
                model=model,
                system_prompt_hash=system_prompt_hash,
                vector=vector,
                threshold=threshold,
                now=now,
            )
        except Exception as exc:
            logger.warning("semantic_cache_lookup_failed", error=str(exc))
            return None

    async def _lookup_pgvector(
        self,
        *,
        org_uuid: uuid.UUID,
        model: str,
        system_prompt_hash: str,
        vector: list[float],
        threshold: float,
    ) -> SemanticCacheHit | None:
        assert self._db.session_factory is not None
        vec_literal = "[" + ",".join(f"{x:.7f}" for x in vector) + "]"
        async with self._db.session_factory() as session:
            # pgvector >= 0.8 iterative scan guarantees high recall under strict tenant WHERE filters
            await session.execute(text("SET LOCAL hnsw.iterative_scan = relaxed_order"))
            await session.execute(text("SET LOCAL hnsw.ef_search = 64"))
            query = text(
                """
                SELECT id, response_payload, provider, upstream_model,
                       1 - (prompt_embedding <=> CAST(:vec AS vector)) AS similarity
                FROM semantic_cache
                WHERE org_id = :org_id
                  AND model = :model
                  AND system_prompt_hash = :sys_hash
                  AND expires_at > now()
                ORDER BY prompt_embedding <=> CAST(:vec AS vector)
                LIMIT 1
                """
            )
            row = (
                await session.execute(
                    query,
                    {
                        "vec": vec_literal,
                        "org_id": org_uuid,
                        "model": model,
                        "sys_hash": system_prompt_hash,
                    },
                )
            ).first()

            if row is None:
                return None
            sim = float(row.similarity)
            if sim < threshold:
                return None

            await session.execute(
                update(SemanticCacheEntry)
                .where(SemanticCacheEntry.id == row.id)
                .values(hit_count=SemanticCacheEntry.hit_count + 1)
            )
            await session.commit()

            return SemanticCacheHit(
                entry_id=row.id,
                response=CanonicalChatResponse.model_validate(row.response_payload),
                provider=str(row.provider),
                upstream_model=str(row.upstream_model),
                similarity=sim,
            )

    async def _lookup_sqlite_fallback(
        self,
        *,
        org_uuid: uuid.UUID,
        model: str,
        system_prompt_hash: str,
        vector: list[float],
        threshold: float,
        now: datetime,
    ) -> SemanticCacheHit | None:
        """Exact tenant-scoped SQL query + cosine match for non-Postgres test runs."""
        assert self._db.session_factory is not None
        async with self._db.session_factory() as session:
            stmt = select(SemanticCacheEntry).where(
                SemanticCacheEntry.org_id == org_uuid,
                SemanticCacheEntry.model == model,
                SemanticCacheEntry.system_prompt_hash == system_prompt_hash,
            )
            rows = (await session.execute(stmt)).scalars().all()

            best_row: SemanticCacheEntry | None = None
            best_sim = -1.0
            for row in rows:
                exp = row.expires_at
                if exp.tzinfo is None:
                    exp = exp.replace(tzinfo=UTC)
                if exp <= now:
                    continue
                stored_vec: Any = row.prompt_embedding
                if not isinstance(stored_vec, list):
                    continue
                sim = cosine_similarity(vector, [float(v) for v in stored_vec])
                if sim > best_sim:
                    best_sim = sim
                    best_row = row

            if best_row is None or best_sim < threshold:
                return None

            best_row.hit_count += 1
            await session.commit()
            return SemanticCacheHit(
                entry_id=best_row.id,
                response=CanonicalChatResponse.model_validate(best_row.response_payload),
                provider=best_row.provider,
                upstream_model=best_row.upstream_model,
                similarity=best_sim,
            )

    async def store(
        self,
        *,
        org_id: str,
        model: str,
        system_prompt_hash: str,
        prompt_text: str,
        response: CanonicalChatResponse,
        provider: str,
        upstream_model: str,
        ttl_seconds: int | None = None,
    ) -> bool:
        if self._db.session_factory is None:
            return False
        vector = await self._embed_fn(prompt_text)
        if not vector:
            return False

        now = datetime.now(UTC)
        entry = SemanticCacheEntry(
            org_id=uuid.UUID(org_id),
            model=model,
            system_prompt_hash=system_prompt_hash,
            prompt_embedding=vector,
            prompt_preview=prompt_text[:256],
            response_payload=response.model_dump(exclude_none=True, mode="json"),
            provider=provider,
            upstream_model=upstream_model,
            prompt_tokens=response.usage.prompt_tokens,
            completion_tokens=response.usage.completion_tokens,
            expires_at=now + timedelta(seconds=ttl_seconds or self._default_ttl),
        )
        try:
            async with self._db.session_factory() as session:
                session.add(entry)
                await session.commit()
            return True
        except Exception as exc:
            logger.warning("semantic_cache_store_failed", error=str(exc))
            return False

    async def invalidate_org(self, org_id: str, *, model: str | None = None) -> int:
        if self._db.session_factory is None:
            return 0
        org_uuid = uuid.UUID(org_id)
        stmt = delete(SemanticCacheEntry).where(SemanticCacheEntry.org_id == org_uuid)
        if model:
            stmt = stmt.where(SemanticCacheEntry.model == model)
        try:
            async with self._db.session_factory() as session:
                res = await session.execute(stmt)
                await session.commit()
                return int(getattr(res, "rowcount", 0) or 0)
        except Exception as exc:
            logger.warning("semantic_cache_invalidate_failed", org_id=org_id, error=str(exc))
            return 0
