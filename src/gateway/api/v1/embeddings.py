"""POST /v1/embeddings endpoint with Auth, Atomic Lua Limits & Cost Reconciliation."""

from __future__ import annotations

import time

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from gateway.auth.middleware import EmbeddingsTenant, enforce_model_allowlist
from gateway.providers.base import CanonicalEmbeddingRequest
from gateway.providers.pricing import PricingCatalog, micros_to_usd
from gateway.providers.registry import ProviderRegistry
from gateway.ratelimit.estimator import TokenEstimator
from gateway.ratelimit.limiter import DistributedRateLimiter

router = APIRouter(prefix="/v1", tags=["data-plane"])


@router.post("/embeddings")
async def create_embeddings(
    payload: CanonicalEmbeddingRequest,
    request: Request,
    tenant: EmbeddingsTenant,
) -> JSONResponse:
    """Unified OpenAI-compatible embeddings endpoint."""
    started = time.perf_counter()
    registry: ProviderRegistry = request.app.state.provider_registry
    estimator: TokenEstimator = request.app.state.token_estimator
    pricing: PricingCatalog = request.app.state.pricing_catalog
    limiter: DistributedRateLimiter = request.app.state.rate_limiter

    await registry.preload_org_credentials(tenant.org_id)
    adapter, upstream_model = registry.resolve_model(payload.model)
    enforce_model_allowlist(
        tenant,
        requested_model=payload.model,
        provider=adapter.provider_name,
        upstream_model=upstream_model,
    )

    estimate = estimator.estimate_embedding_request(payload, model_name=upstream_model)
    est_cost_micros = pricing.calculate_cost_micros(
        adapter.provider_name,
        upstream_model,
        prompt_tokens=estimate.prompt_tokens,
        completion_tokens=0,
    )
    request_id = str(getattr(request.state, "request_id", "req_unknown"))
    reservation = await limiter.check_and_reserve(
        tenant,
        request_id=request_id,
        est_tokens=estimate.total_reserved_tokens,
        est_cost_micros=est_cost_micros,
    )

    try:
        result = await adapter.embeddings(
            payload, upstream_model=upstream_model, org_id=tenant.org_id
        )
    except Exception:
        await limiter.reconcile(reservation, actual_tokens=0, actual_cost_micros=0)
        raise

    actual_tokens = result.usage.total_tokens or result.usage.prompt_tokens or estimate.prompt_tokens
    actual_micros = pricing.calculate_cost_micros(
        adapter.provider_name,
        upstream_model,
        prompt_tokens=actual_tokens,
        completion_tokens=0,
    )
    await limiter.reconcile(
        reservation,
        actual_tokens=actual_tokens,
        actual_cost_micros=actual_micros,
    )

    latency_ms = int((time.perf_counter() - started) * 1000)
    return JSONResponse(
        content=result.model_dump(exclude_none=True, mode="json"),
        headers={
            "X-Gateway-Provider": adapter.provider_name,
            "X-Gateway-Model": upstream_model,
            "X-Gateway-Cache-Status": "MISS",
            "X-Gateway-Fallback-Count": "0",
            "X-Gateway-Latency-Ms": str(latency_ms),
            "X-Gateway-Cost-USD": f"{micros_to_usd(actual_micros):.6f}",
            **reservation.rate_limit_headers(),
        },
    )
