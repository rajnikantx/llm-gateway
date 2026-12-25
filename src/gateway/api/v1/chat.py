"""POST /v1/chat/completions with Auth, Lua Limits, Routing, Circuit Breakers & Pre-First-Token Failover."""

from __future__ import annotations

import time
from typing import Literal, cast

from fastapi import APIRouter, Request, Response
from fastapi.responses import JSONResponse, StreamingResponse

from gateway.auth.middleware import ChatTenant
from gateway.core.sse import StreamMetadata, stream_sse_chunks
from gateway.providers.base import CanonicalChatRequest, UsageInfo
from gateway.providers.pricing import PricingCatalog, micros_to_usd
from gateway.ratelimit.estimator import TokenEstimator
from gateway.ratelimit.limiter import DistributedRateLimiter
from gateway.routing.circuit_breaker import SharedCircuitBreaker
from gateway.routing.failover import FailoverExecutor
from gateway.routing.router import RoutingEngine, RoutingStrategy

router = APIRouter(prefix="/v1", tags=["data-plane"])

_VALID_STRATEGIES = {"direct", "alias", "latency", "cost"}


@router.post("/chat/completions")
async def chat_completions(
    payload: CanonicalChatRequest,
    request: Request,
    tenant: ChatTenant,
) -> Response:
    """Unified OpenAI-compatible chat completions endpoint (JSON & SSE)."""
    started = time.perf_counter()
    router_engine: RoutingEngine = request.app.state.routing_engine
    failover: FailoverExecutor = request.app.state.failover_executor
    cb: SharedCircuitBreaker = request.app.state.circuit_breaker
    estimator: TokenEstimator = request.app.state.token_estimator
    pricing: PricingCatalog = request.app.state.pricing_catalog
    limiter: DistributedRateLimiter = request.app.state.rate_limiter

    # Optional per-request routing strategy header override (e.g., X-Gateway-Strategy: latency|cost)
    raw_strategy = (request.headers.get("X-Gateway-Strategy") or "").strip().lower()
    strategy_override: RoutingStrategy | None = (
        cast(Literal["direct", "alias", "latency", "cost"], raw_strategy)
        if raw_strategy in _VALID_STRATEGIES
        else None
    )

    estimate = estimator.estimate_chat_request(payload, model_name=payload.model)

    # Layer 6: Resolve capability-checked, allowlist-verified, strategy-ranked candidates
    candidates, routing_policy = await router_engine.resolve_candidates(
        payload,
        tenant,
        est_prompt_tokens=estimate.prompt_tokens,
        est_output_tokens=estimate.reserved_output_tokens,
        strategy_override=strategy_override,
    )
    primary_cand = candidates[0]

    # Layer 3: Pre-flight atomic Redis Lua RPM/TPM/USD reservation (priced against primary candidate)
    est_cost_micros = pricing.calculate_cost_micros(
        primary_cand.provider,
        primary_cand.upstream_model,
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

    if payload.stream:
        try:
            stream_res = await failover.execute_stream(
                payload,
                candidates,
                max_retries_per_candidate=routing_policy.max_retries,
            )
        except Exception:
            await limiter.reconcile(reservation, actual_tokens=0, actual_cost_micros=0)
            raise

        chosen = stream_res.candidate

        async def _on_stream_complete(usage: UsageInfo | None, partial: bool) -> float:
            if partial:
                await cb.record_failure(chosen.provider, chosen.upstream_model)

            if usage is not None:
                p_toks = usage.prompt_tokens
                c_toks = usage.completion_tokens
                tot_toks = usage.total_tokens or (p_toks + c_toks)
            else:
                p_toks = estimate.prompt_tokens
                c_toks = 0
                tot_toks = p_toks

            actual_micros = pricing.calculate_cost_micros(
                chosen.provider,
                chosen.upstream_model,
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
            provider=chosen.provider,
            model=chosen.upstream_model,
            cache_status="MISS",
            fallback_count=stream_res.fallback_count,
            started_at_monotonic=started,
            ttft_ms=stream_res.ttft_ms,
        )
        sse_headers = {
            "X-Gateway-Provider": chosen.provider,
            "X-Gateway-Model": chosen.upstream_model,
            "X-Gateway-Cache-Status": "MISS",
            "X-Gateway-Fallback-Count": str(stream_res.fallback_count),
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
            **reservation.rate_limit_headers(),
        }
        return StreamingResponse(
            stream_sse_chunks(
                request,
                stream_res.chunk_iter,
                meta=meta,
                first_chunk=stream_res.first_chunk,
                on_complete=_on_stream_complete,
            ),
            media_type="text/event-stream",
            headers=sse_headers,
        )

    try:
        json_res = await failover.execute_json(
            payload,
            candidates,
            max_retries_per_candidate=routing_policy.max_retries,
        )
    except Exception:
        await limiter.reconcile(reservation, actual_tokens=0, actual_cost_micros=0)
        raise

    chosen = json_res.candidate
    actual_micros = pricing.calculate_cost_micros(
        chosen.provider,
        chosen.upstream_model,
        prompt_tokens=json_res.response.usage.prompt_tokens,
        completion_tokens=json_res.response.usage.completion_tokens,
    )
    actual_total_tokens = json_res.response.usage.total_tokens or (
        json_res.response.usage.prompt_tokens + json_res.response.usage.completion_tokens
    )
    await limiter.reconcile(
        reservation,
        actual_tokens=actual_total_tokens,
        actual_cost_micros=actual_micros,
    )

    latency_ms = int((time.perf_counter() - started) * 1000)
    json_headers = {
        "X-Gateway-Provider": chosen.provider,
        "X-Gateway-Model": chosen.upstream_model,
        "X-Gateway-Cache-Status": "MISS",
        "X-Gateway-Fallback-Count": str(json_res.fallback_count),
        "X-Gateway-Latency-Ms": str(latency_ms),
        "X-Gateway-Cost-USD": f"{micros_to_usd(actual_micros):.6f}",
        "X-Gateway-Tokens-Total": str(actual_total_tokens),
        **reservation.rate_limit_headers(),
    }
    return JSONResponse(
        content=json_res.response.model_dump(exclude_none=True, mode="json"),
        headers=json_headers,
    )
