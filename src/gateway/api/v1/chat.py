"""POST /v1/chat/completions endpoint with Auth, Atomic Lua Limits, Cost Reconciliation & SSE."""

from __future__ import annotations

import time

from fastapi import APIRouter, Request, Response
from fastapi.responses import JSONResponse, StreamingResponse

from gateway.auth.middleware import ChatTenant, enforce_model_allowlist
from gateway.core.sse import StreamMetadata, stream_sse_chunks
from gateway.providers.base import CanonicalChatRequest, UsageInfo
from gateway.providers.pricing import PricingCatalog, micros_to_usd
from gateway.providers.registry import ProviderRegistry
from gateway.ratelimit.estimator import TokenEstimator
from gateway.ratelimit.limiter import DistributedRateLimiter

router = APIRouter(prefix="/v1", tags=["data-plane"])


@router.post("/chat/completions")
async def chat_completions(
    payload: CanonicalChatRequest,
    request: Request,
    tenant: ChatTenant,
) -> Response:
    """Unified OpenAI-compatible chat completions endpoint (JSON & SSE)."""
    started = time.perf_counter()
    registry: ProviderRegistry = request.app.state.provider_registry
    estimator: TokenEstimator = request.app.state.token_estimator
    pricing: PricingCatalog = request.app.state.pricing_catalog
    limiter: DistributedRateLimiter = request.app.state.rate_limiter

    adapter, upstream_model = registry.resolve_model(payload.model)
    enforce_model_allowlist(
        tenant,
        requested_model=payload.model,
        provider=adapter.provider_name,
        upstream_model=upstream_model,
    )

    # Layer 3: Pre-flight token estimate + atomic Redis Lua RPM/TPM/USD reservation
    estimate = estimator.estimate_chat_request(payload, model_name=upstream_model)
    est_cost_micros = pricing.calculate_cost_micros(
        adapter.provider_name,
        upstream_model,
        prompt_tokens=estimate.prompt_tokens,
        completion_tokens=estimate.reserved_output_tokens,
    )
    request_id = str(getattr(request.state, "request_id", "req_unknown"))
    reservation = await limiter.check_and_reserve(
        tenant,
        request_id=request_id,
        est_tokens=estimate.total_reserved_tokens,
        est_cost_micros=est_cost_micros,
    )

    base_headers = {
        "X-Gateway-Provider": adapter.provider_name,
        "X-Gateway-Model": upstream_model,
        "X-Gateway-Cache-Status": "MISS",
        "X-Gateway-Fallback-Count": "0",
        **reservation.rate_limit_headers(),
    }

    if payload.stream:
        try:
            chunk_iter = adapter.chat_completions_stream(payload, upstream_model=upstream_model)
            first_chunk = await anext(chunk_iter, None)
        except Exception:
            await limiter.reconcile(reservation, actual_tokens=0, actual_cost_micros=0)
            raise

        ttft_ms = int((time.perf_counter() - started) * 1000)

        async def _on_stream_complete(usage: UsageInfo | None, partial: bool) -> float:
            if usage is not None:
                p_toks = usage.prompt_tokens
                c_toks = usage.completion_tokens
                tot_toks = usage.total_tokens or (p_toks + c_toks)
            elif partial:
                p_toks = estimate.prompt_tokens
                c_toks = 0
                tot_toks = p_toks
            else:
                p_toks = estimate.prompt_tokens
                c_toks = 0
                tot_toks = p_toks

            actual_micros = pricing.calculate_cost_micros(
                adapter.provider_name,
                upstream_model,
                prompt_tokens=p_toks,
                completion_tokens=c_toks,
            )
            await limiter.reconcile(
                reservation,
                actual_tokens=tot_toks,
                actual_cost_micros=actual_micros,
            )
            return float(micros_to_usd(actual_micros))

        meta = StreamMetadata(
            provider=adapter.provider_name,
            model=upstream_model,
            cache_status="MISS",
            fallback_count=0,
            started_at_monotonic=started,
            ttft_ms=ttft_ms,
        )
        sse_headers = {
            **base_headers,
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        }
        return StreamingResponse(
            stream_sse_chunks(
                request,
                chunk_iter,
                meta=meta,
                first_chunk=first_chunk,
                on_complete=_on_stream_complete,
            ),
            media_type="text/event-stream",
            headers=sse_headers,
        )

    try:
        result = await adapter.chat_completions(payload, upstream_model=upstream_model)
    except Exception:
        await limiter.reconcile(reservation, actual_tokens=0, actual_cost_micros=0)
        raise

    actual_micros = pricing.calculate_cost_micros(
        adapter.provider_name,
        upstream_model,
        prompt_tokens=result.usage.prompt_tokens,
        completion_tokens=result.usage.completion_tokens,
    )
    actual_total_tokens = result.usage.total_tokens or (
        result.usage.prompt_tokens + result.usage.completion_tokens
    )
    await limiter.reconcile(
        reservation,
        actual_tokens=actual_total_tokens,
        actual_cost_micros=actual_micros,
    )

    latency_ms = int((time.perf_counter() - started) * 1000)
    json_headers = {
        **base_headers,
        "X-Gateway-Latency-Ms": str(latency_ms),
        "X-Gateway-Cost-USD": f"{micros_to_usd(actual_micros):.6f}",
        "X-Gateway-Tokens-Total": str(actual_total_tokens),
    }
    return JSONResponse(
        content=result.model_dump(exclude_none=True, mode="json"),
        headers=json_headers,
    )
