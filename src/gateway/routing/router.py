"""Multi-strategy LLM Routing Engine (direct, alias, EWMA TTFT latency, cost)."""

from __future__ import annotations

import random
import uuid
from dataclasses import dataclass
from typing import Literal, cast

from pydantic import BaseModel, Field

from gateway.api.errors import AuthorizationError, BadRequestError
from gateway.core.context import TenantContext
from gateway.db.models import RoutingPolicy
from gateway.db.session import DatabaseManager
from gateway.providers.base import BaseProviderAdapter, CanonicalChatRequest
from gateway.providers.pricing import PricingCatalog
from gateway.providers.registry import ProviderRegistry
from gateway.routing.circuit_breaker import SharedCircuitBreaker

RoutingStrategy = Literal["direct", "alias", "latency", "cost"]

DEFAULT_PLATFORM_ALIASES: dict[str, list[str]] = {
    "fast": [
        "groq/llama-3.1-8b-instant",
        "gemini/gemini-2.0-flash",
        "openai/gpt-4o-mini",
    ],
    "cheap": [
        "local/llama3.2",
        "groq/llama-3.1-8b-instant",
        "gemini/gemini-2.0-flash",
        "openai/gpt-4o-mini",
    ],
    "balanced": [
        "openai/gpt-4o-mini",
        "anthropic/claude-3-5-haiku-latest",
        "gemini/gemini-2.0-flash",
    ],
    "smart": [
        "openai/gpt-4o",
        "anthropic/claude-3-5-sonnet-latest",
        "gemini/gemini-2.5-pro",
    ],
}

DEFAULT_FALLBACK_CHAINS: dict[str, list[str]] = {
    "gpt-4o": ["openai/gpt-4o", "anthropic/claude-3-5-sonnet-latest", "gemini/gemini-2.5-pro"],
    "gpt-4o-mini": ["openai/gpt-4o-mini", "gemini/gemini-2.0-flash", "groq/llama-3.1-8b-instant"],
    "claude-3-5-sonnet-latest": [
        "anthropic/claude-3-5-sonnet-latest",
        "openai/gpt-4o",
        "gemini/gemini-2.5-pro",
    ],
}


class EffectiveRoutingPolicy(BaseModel):
    """Resolved routing policy merging tenant DB config with platform defaults."""

    strategy: RoutingStrategy = "direct"
    aliases: dict[str, list[str]] = Field(default_factory=lambda: dict(DEFAULT_PLATFORM_ALIASES))
    fallback_chains: dict[str, list[str]] = Field(
        default_factory=lambda: dict(DEFAULT_FALLBACK_CHAINS)
    )
    max_retries: int = 2
    timeout_ms: int = 30000


@dataclass(frozen=True)
class RouteCandidate:
    """Single executable provider/model candidate produced by the router."""

    provider: str
    upstream_model: str
    adapter: BaseProviderAdapter
    estimated_cost_micros: int = 0
    ewma_ttft_ms: float | None = None


class RoutingEngine:
    """Resolves requests into ordered, capability-verified, health-ranked candidates."""

    def __init__(
        self,
        registry: ProviderRegistry,
        pricing: PricingCatalog,
        circuit_breaker: SharedCircuitBreaker,
        db: DatabaseManager,
        *,
        exploration_epsilon: float = 0.05,
    ) -> None:
        self._registry = registry
        self._pricing = pricing
        self._cb = circuit_breaker
        self._db = db
        self._exploration_epsilon = exploration_epsilon

    async def load_policy(self, tenant: TenantContext) -> EffectiveRoutingPolicy:
        """Load tenant's routing policy from DB (if assigned) merged with defaults."""
        merged_aliases = {k: list(v) for k, v in DEFAULT_PLATFORM_ALIASES.items()}
        merged_fallbacks = {k: list(v) for k, v in DEFAULT_FALLBACK_CHAINS.items()}

        if not tenant.routing_policy_id or self._db.session_factory is None:
            return EffectiveRoutingPolicy(aliases=merged_aliases, fallback_chains=merged_fallbacks)

        try:
            policy_uuid = uuid.UUID(tenant.routing_policy_id)
            async with self._db.session_factory() as session:
                row = await session.get(RoutingPolicy, policy_uuid)
            if row is None:
                return EffectiveRoutingPolicy(
                    aliases=merged_aliases, fallback_chains=merged_fallbacks
                )
            for k, v in (row.aliases or {}).items():
                if isinstance(v, list):
                    merged_aliases[str(k)] = [str(item) for item in v]
            for k, v in (row.fallback_chains or {}).items():
                if isinstance(v, list):
                    merged_fallbacks[str(k)] = [str(item) for item in v]
            strategy_val: RoutingStrategy = (
                cast(RoutingStrategy, row.strategy)
                if row.strategy in ("direct", "alias", "latency", "cost")
                else "direct"
            )
            return EffectiveRoutingPolicy(
                strategy=strategy_val,
                aliases=merged_aliases,
                fallback_chains=merged_fallbacks,
                max_retries=row.max_retries,
                timeout_ms=row.timeout_ms,
            )
        except Exception:
            return EffectiveRoutingPolicy(aliases=merged_aliases, fallback_chains=merged_fallbacks)

    async def resolve_candidates(
        self,
        req: CanonicalChatRequest,
        tenant: TenantContext,
        *,
        policy: EffectiveRoutingPolicy | None = None,
        est_prompt_tokens: int = 500,
        est_output_tokens: int = 500,
        strategy_override: RoutingStrategy | None = None,
    ) -> tuple[list[RouteCandidate], EffectiveRoutingPolicy]:
        """Build ordered, capability-filtered, strategy-ranked provider candidates."""
        active_policy = policy or await self.load_policy(tenant)
        requested = req.model.strip()

        # 1. Expand aliases or direct + fallback chain
        raw_targets: list[str] = []
        is_alias_request = requested in active_policy.aliases
        if is_alias_request:
            # Verify alias itself is allowed if an allowlist exists
            if tenant.allowed_models is not None and not tenant.is_model_allowed(requested):
                # Allow if at least one concrete target inside the alias is permitted
                permitted_any = any(
                    tenant.is_model_allowed(target) for target in active_policy.aliases[requested]
                )
                if not permitted_any:
                    raise AuthorizationError(
                        f"Model alias '{requested}' is not permitted for this API key.",
                        code="model_not_allowed",
                    )
            raw_targets.extend(active_policy.aliases[requested])
        else:
            raw_targets.append(requested)
            # Append fallback chain by exact requested name or bare upstream name
            bare = requested.split("/", 1)[1] if "/" in requested else requested
            chain = active_policy.fallback_chains.get(requested) or active_policy.fallback_chains.get(
                bare, []
            )
            for fb in chain:
                if fb not in raw_targets:
                    raw_targets.append(fb)

        # 2. Resolve each target to (adapter, upstream_model) & filter by capabilities + allowlist
        needs_tools = bool(req.tools)
        needs_json_schema = bool(
            req.response_format is not None and req.response_format.type == "json_schema"
        )
        seen: set[tuple[str, str]] = set()
        candidates: list[RouteCandidate] = []
        denied_primary = False

        for idx, target in enumerate(raw_targets):
            try:
                adapter, upstream_model = self._registry.resolve_model(target)
            except BadRequestError:
                if idx == 0 and not is_alias_request:
                    raise
                continue

            key_pair = (adapter.provider_name, upstream_model)
            if key_pair in seen:
                continue
            seen.add(key_pair)

            # Skip unconfigured fallback providers so we never waste retries on missing API keys
            if (idx > 0 or is_alias_request) and not self._registry.is_provider_configured(
                adapter.provider_name,
                org_id=tenant.org_id,
            ):
                continue

            # Enforce per-key allowlist (aliases explicitly allowed unlock their concrete targets)
            alias_whitelisted = is_alias_request and tenant.is_model_allowed(requested)
            if not alias_whitelisted and not tenant.is_model_allowed(
                target,
                provider=adapter.provider_name,
                upstream_model=upstream_model,
            ):
                if idx == 0 and not is_alias_request:
                    denied_primary = True
                continue

            pricing_info = self._pricing.get_pricing(adapter.provider_name, upstream_model)
            if needs_tools and not pricing_info.supports_tools:
                continue
            if needs_json_schema and not pricing_info.supports_json_schema:
                continue
            if est_prompt_tokens > pricing_info.context_window:
                continue

            cost_micros = self._pricing.calculate_cost_micros(
                adapter.provider_name,
                upstream_model,
                prompt_tokens=est_prompt_tokens,
                completion_tokens=est_output_tokens,
            )
            ewma = await self._cb.get_ewma_ttft(adapter.provider_name, upstream_model)
            candidates.append(
                RouteCandidate(
                    provider=adapter.provider_name,
                    upstream_model=upstream_model,
                    adapter=adapter,
                    estimated_cost_micros=cost_micros,
                    ewma_ttft_ms=ewma,
                )
            )

        if denied_primary and not candidates:
            raise AuthorizationError(
                f"Model '{requested}' is not permitted for this API key.",
                code="model_not_allowed",
            )
        if not candidates:
            raise BadRequestError(
                f"No capable provider candidates available for model '{requested}'.",
                code="no_capable_candidates",
                param="model",
            )

        # 3. Apply routing strategy ranking
        strategy = strategy_override or active_policy.strategy
        if strategy == "cost":
            candidates.sort(key=lambda c: c.estimated_cost_micros)
        elif strategy == "latency":
            candidates = self._rank_by_ewma_latency(candidates)

        return candidates, active_policy

    def _rank_by_ewma_latency(self, candidates: list[RouteCandidate]) -> list[RouteCandidate]:
        """Sort ascending by EWMA TTFT with exploration epsilon for unmeasured candidates."""
        if len(candidates) <= 1:
            return candidates

        unmeasured = [c for c in candidates if c.ewma_ttft_ms is None]
        measured = sorted(
            [c for c in candidates if c.ewma_ttft_ms is not None],
            key=lambda c: c.ewma_ttft_ms if c.ewma_ttft_ms is not None else float("inf"),
        )

        # If none measured yet, preserve configured order
        if not measured:
            return candidates

        # With exploration_epsilon probability, promote an unmeasured candidate first to measure TTFT
        if unmeasured and random.random() < self._exploration_epsilon:
            promoted = unmeasured[0]
            return [promoted, *measured, *unmeasured[1:]]

        return [*measured, *unmeasured]
