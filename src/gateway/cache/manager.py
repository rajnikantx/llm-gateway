"""Two-Tier Cache Coordinator (Tier-1 Redis Exact -> Tier-2 pgvector Semantic + Async Write-Back)."""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Literal

from gateway.cache.canonical import CacheEligibility, evaluate_cacheability
from gateway.cache.exact import ExactCacheStore
from gateway.cache.semantic import SemanticCacheStore
from gateway.core.context import TenantContext
from gateway.observability.logging import get_logger
from gateway.providers.base import CanonicalChatRequest, CanonicalChatResponse

logger = get_logger(__name__)

CacheHitTier = Literal["HIT_EXACT", "HIT_SEMANTIC"]


@dataclass(frozen=True)
class CacheLookupOutcome:
    """Result of checking Tier-1 Exact and Tier-2 Semantic caches."""

    eligibility: CacheEligibility
    status: Literal["HIT_EXACT", "HIT_SEMANTIC", "MISS", "BYPASS"]
    response: CanonicalChatResponse | None = None
    provider: str | None = None
    upstream_model: str | None = None
    similarity: float | None = None


class TwoTierCacheManager:
    """Coordinates Tier-1 Exact, Tier-2 Semantic, promotion, and non-blocking write-backs."""

    def __init__(
        self,
        exact_store: ExactCacheStore,
        semantic_store: SemanticCacheStore,
    ) -> None:
        self.exact = exact_store
        self.semantic = semantic_store
        self._bg_tasks: set[asyncio.Task[None]] = set()

    def _spawn(self, coro: object) -> None:
        task: asyncio.Task[None] = asyncio.create_task(coro)  # type: ignore[arg-type]
        self._bg_tasks.add(task)
        task.add_done_callback(self._bg_tasks.discard)

    async def drain(self) -> None:
        """Wait for any in-flight background cache writes before shutdown or assertions."""
        if not self._bg_tasks:
            return
        await asyncio.gather(*list(self._bg_tasks), return_exceptions=True)

    async def lookup(
        self,
        req: CanonicalChatRequest,
        *,
        tenant: TenantContext,
        model_scope: str,
        headers: Mapping[str, str],
        pii_detected: bool = False,
    ) -> CacheLookupOutcome:
        eligibility = evaluate_cacheability(req, headers=headers, pii_detected=pii_detected)
        if not eligibility.eligible:
            return CacheLookupOutcome(eligibility=eligibility, status="BYPASS")

        # Tier 1: Exact match in Redis (< 10 ms)
        exact_hit = await self.exact.get(
            org_id=tenant.org_id,
            model=model_scope,
            system_prompt_hash=eligibility.system_prompt_hash,
            request_hash=eligibility.request_hash,
        )
        if exact_hit is not None:
            return CacheLookupOutcome(
                eligibility=eligibility,
                status="HIT_EXACT",
                response=exact_hit.response,
                provider=exact_hit.provider,
                upstream_model=exact_hit.upstream_model,
                similarity=1.0,
            )

        # Tier 2: Semantic match in pgvector (< 35 ms, single-turn only)
        if eligibility.semantic_eligible and eligibility.single_turn_prompt is not None:
            sem_hit = await self.semantic.lookup(
                org_id=tenant.org_id,
                model=model_scope,
                system_prompt_hash=eligibility.system_prompt_hash,
                prompt_text=eligibility.single_turn_prompt,
            )
            if sem_hit is not None:
                # Promote semantic hit to Tier-1 Exact Cache for < 10 ms subsequent hits
                self._spawn(
                    self.exact.set(
                        org_id=tenant.org_id,
                        model=model_scope,
                        system_prompt_hash=eligibility.system_prompt_hash,
                        request_hash=eligibility.request_hash,
                        response=sem_hit.response,
                        provider=sem_hit.provider,
                        upstream_model=sem_hit.upstream_model,
                    )
                )
                return CacheLookupOutcome(
                    eligibility=eligibility,
                    status="HIT_SEMANTIC",
                    response=sem_hit.response,
                    provider=sem_hit.provider,
                    upstream_model=sem_hit.upstream_model,
                    similarity=sem_hit.similarity,
                )

        return CacheLookupOutcome(eligibility=eligibility, status="MISS")

    def schedule_write_back(
        self,
        *,
        eligibility: CacheEligibility,
        tenant: TenantContext,
        model_scope: str,
        response: CanonicalChatResponse,
        provider: str,
        upstream_model: str,
        pii_detected: bool = False,
    ) -> None:
        """Schedule non-blocking cache population after a successful unredacted completion."""
        if not eligibility.eligible or pii_detected:
            return

        async def _write() -> None:
            try:
                await self.exact.set(
                    org_id=tenant.org_id,
                    model=model_scope,
                    system_prompt_hash=eligibility.system_prompt_hash,
                    request_hash=eligibility.request_hash,
                    response=response,
                    provider=provider,
                    upstream_model=upstream_model,
                )
                if eligibility.semantic_eligible and eligibility.single_turn_prompt is not None:
                    await self.semantic.store(
                        org_id=tenant.org_id,
                        model=model_scope,
                        system_prompt_hash=eligibility.system_prompt_hash,
                        prompt_text=eligibility.single_turn_prompt,
                        response=response,
                        provider=provider,
                        upstream_model=upstream_model,
                    )
            except Exception as exc:
                logger.warning("cache_write_back_failed", error=str(exc))

        self._spawn(_write())

    async def invalidate(self, org_id: str, *, model: str | None = None) -> dict[str, int]:
        """Invalidate both Tier-1 Exact and Tier-2 Semantic entries for an org."""
        exact_deleted, semantic_deleted = await asyncio.gather(
            self.exact.invalidate_org(org_id, model=model),
            self.semantic.invalidate_org(org_id, model=model),
        )
        return {
            "exact_deleted": exact_deleted,
            "semantic_deleted": semantic_deleted,
        }
