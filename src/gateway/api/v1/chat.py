"""POST /v1/chat/completions with full Layers 2-9: Auth, Lua, Guardrails, Cache, Routing, SSE & Observability."""

from __future__ import annotations

import time
from decimal import Decimal
from typing import Literal, cast

from fastapi import APIRouter, Request, Response
from fastapi.responses import JSONResponse, StreamingResponse

from gateway.api.errors import GatewayError
from gateway.auth.middleware import ChatTenant
from gateway.cache.manager import TwoTierCacheManager
from gateway.core.sse import StreamMetadata, replay_response_as_sse, stream_sse_chunks
from gateway.guardrails.engine import GuardrailEngine
from gateway.observability.audit_writer import AsyncAuditWriter, AuditEvent
from gateway.observability.metrics import GatewayMetrics
from gateway.observability.tracing import trace_span
from gateway.providers.base import (
    CanonicalChatRequest,
    CanonicalChatResponse,
    ChatCompletionChoice,
    ChatMessage,
    UsageInfo,
)
from gateway.providers.pricing import PricingCatalog, micros_to_usd
from gateway.providers.registry import ProviderRegistry
from gateway.ratelimit.estimator import TokenEstimator
from gateway.ratelimit.limiter import DistributedRateLimiter
from gateway.routing.circuit_breaker import SharedCircuitBreaker
from gateway.routing.failover import FailoverExecutor
from gateway.routing.router import RoutingEngine, RoutingStrategy

router = APIRouter(prefix="/v1", tags=["data-plane"])

_VALID_STRATEGIES = {"direct", "alias", "latency", "cost"}


def _prompt_preview(req: CanonicalChatRequest) -> str:
    parts = [m.text_content() for m in req.messages if m.role == "user" and m.text_content()]
    return " | ".join(parts)[:500]


@router.post("/chat/completions")
async def chat_completions(
    payload: CanonicalChatRequest,
    request: Request,
    tenant: ChatTenant,
) -> Response:
    """Unified OpenAI-compatible chat completions endpoint (JSON & SSE)."""
    started = time.perf_counter()
    router_engine: RoutingEngine = request.app.state.routing_engine
    registry: ProviderRegistry = request.app.state.provider_registry
    failover: FailoverExecutor = request.app.state.failover_executor
    cb: SharedCircuitBreaker = request.app.state.circuit_breaker
    estimator: TokenEstimator = request.app.state.token_estimator
    pricing: PricingCatalog = request.app.state.pricing_catalog
    limiter: DistributedRateLimiter = request.app.state.rate_limiter
    guardrails: GuardrailEngine = request.app.state.guardrail_engine
    cache_mgr: TwoTierCacheManager = request.app.state.cache_manager
    metrics: GatewayMetrics = request.app.state.metrics
    audit: AsyncAuditWriter = request.app.state.audit_writer
    request_id = str(getattr(request.state, "request_id", "req_unknown"))

    raw_strategy = (request.headers.get("X-Gateway-Strategy") or "").strip().lower()
    strategy_override: RoutingStrategy | None = (
        cast(Literal["direct", "alias", "latency", "cost"], raw_strategy)
        if raw_strategy in _VALID_STRATEGIES
        else None
    )

    await registry.preload_org_credentials(tenant.org_id)
    estimate = estimator.estimate_chat_request(payload, model_name=payload.model)

    with trace_span("L6.routing.resolve", {"model": payload.model}):
        candidates, routing_policy = await router_engine.resolve_candidates(
            payload,
            tenant,
            est_prompt_tokens=estimate.prompt_tokens,
            est_output_tokens=estimate.reserved_output_tokens,
            strategy_override=strategy_override,
        )
    primary_cand = candidates[0]
    cache_model_scope = payload.model.strip()

    # Layer 3: Atomic Redis Lua RPM/TPM/USD reservation
    est_cost_micros = pricing.calculate_cost_micros(
        primary_cand.provider,
        primary_cand.upstream_model,
        prompt_tokens=estimate.prompt_tokens,
        completion_tokens=estimate.reserved_output_tokens,
    )
    try:
        with trace_span("L3.ratelimit", {"org_id": tenant.org_id}):
            reservation = await limiter.check_and_reserve(
                tenant,
                request_id=request_id,
                est_tokens=estimate.total_reserved_tokens,
                est_cost_micros=est_cost_micros,
            )
    except GatewayError as exc:
        lat_ms = int((time.perf_counter() - started) * 1000)
        metrics.record_request(
            org_id=tenant.org_id,
            team_id=tenant.team_id,
            provider=primary_cand.provider,
            model=primary_cand.upstream_model,
            status_code=exc.status_code,
            cache_status="BYPASS",
            is_stream=payload.stream,
            latency_ms=lat_ms,
        )
        audit.enqueue(
            AuditEvent(
                request_id=request_id,
                org_id=tenant.org_id,
                team_id=tenant.team_id,
                api_key_id=tenant.key_id,
                billing_tag=tenant.billing_tag,
                endpoint="/v1/chat/completions",
                requested_model=payload.model,
                resolved_provider=primary_cand.provider,
                resolved_model=primary_cand.upstream_model,
                is_stream=payload.stream,
                status_code=exc.status_code,
                cache_status="BYPASS",
                latency_ms=lat_ms,
                error_code=exc.code,
            )
        )
        raise

    # Layer 4: Input Guardrails (secrets, PII vaulting, prompt-injection)
    try:
        with trace_span("L4.guardrails_in", {"org_id": tenant.org_id}):
            guard_in = await guardrails.inspect_input(
                payload,
                tenant=tenant,
                request_id=request_id,
            )
    except GatewayError as exc:
        await limiter.reconcile(reservation, actual_tokens=0, actual_cost_micros=0)
        lat_ms = int((time.perf_counter() - started) * 1000)
        metrics.record_guardrail(
            org_id=tenant.org_id,
            stage="input",
            category=exc.code or "guardrail",
            action="block",
        )
        metrics.record_request(
            org_id=tenant.org_id,
            team_id=tenant.team_id,
            provider=primary_cand.provider,
            model=primary_cand.upstream_model,
            status_code=exc.status_code,
            cache_status="BYPASS",
            is_stream=payload.stream,
            latency_ms=lat_ms,
        )
        audit.enqueue(
            AuditEvent(
                request_id=request_id,
                org_id=tenant.org_id,
                team_id=tenant.team_id,
                api_key_id=tenant.key_id,
                billing_tag=tenant.billing_tag,
                endpoint="/v1/chat/completions",
                requested_model=payload.model,
                resolved_provider=primary_cand.provider,
                resolved_model=primary_cand.upstream_model,
                is_stream=payload.stream,
                status_code=exc.status_code,
                cache_status="BYPASS",
                guardrail_action="BLOCKED",
                guardrail_reasons=[exc.code or "guardrail_blocked"],
                latency_ms=lat_ms,
                error_code=exc.code,
            )
        )
        raise
    except Exception:
        await limiter.reconcile(reservation, actual_tokens=0, actual_cost_micros=0)
        raise

    if guard_in.action and guard_in.reasons:
        for reason in guard_in.reasons:
            metrics.record_guardrail(
                org_id=tenant.org_id,
                stage="input",
                category=reason.split(":", 1)[0],
                action=guard_in.action.lower(),
            )

    sanitized_payload = guard_in.sanitized_request
    vault = guard_in.vault
    guardrail_policy = guard_in.policy
    safe_prompt_preview = _prompt_preview(sanitized_payload)

    # Layer 5: Two-Tier Cache Lookup
    with trace_span("L5.cache.lookup", {"org_id": tenant.org_id}):
        cache_outcome = await cache_mgr.lookup(
            sanitized_payload,
            tenant=tenant,
            model_scope=cache_model_scope,
            headers=request.headers,
            pii_detected=guard_in.pii_or_secret_detected,
        )

    if cache_outcome.response is not None and cache_outcome.status in ("HIT_EXACT", "HIT_SEMANTIC"):
        await limiter.reconcile(reservation, actual_tokens=0, actual_cost_micros=0)
        await vault.destroy()
        hit_provider = cache_outcome.provider or primary_cand.provider
        hit_model = cache_outcome.upstream_model or primary_cand.upstream_model
        latency_ms = int((time.perf_counter() - started) * 1000)

        saved_micros = pricing.calculate_cost_micros(
            hit_provider,
            hit_model,
            prompt_tokens=cache_outcome.response.usage.prompt_tokens,
            completion_tokens=cache_outcome.response.usage.completion_tokens,
        )
        saved_usd = micros_to_usd(saved_micros)
        cached_reply_preview = (
            cache_outcome.response.choices[0].message.text_content()[:500]
            if cache_outcome.response.choices
            else None
        )

        metrics.record_request(
            org_id=tenant.org_id,
            team_id=tenant.team_id,
            provider=hit_provider,
            model=hit_model,
            status_code=200,
            cache_status=cache_outcome.status,
            is_stream=sanitized_payload.stream,
            latency_ms=latency_ms,
            ttft_ms=latency_ms if sanitized_payload.stream else None,
            cost_usd=0.0,
            saved_cost_usd=float(saved_usd),
        )
        audit.enqueue(
            AuditEvent(
                request_id=request_id,
                org_id=tenant.org_id,
                team_id=tenant.team_id,
                api_key_id=tenant.key_id,
                billing_tag=tenant.billing_tag,
                endpoint="/v1/chat/completions",
                requested_model=payload.model,
                resolved_provider=hit_provider,
                resolved_model=hit_model,
                is_stream=sanitized_payload.stream,
                status_code=200,
                cache_status=cache_outcome.status,
                prompt_tokens=cache_outcome.response.usage.prompt_tokens,
                completion_tokens=cache_outcome.response.usage.completion_tokens,
                total_tokens=cache_outcome.response.usage.total_tokens,
                cost_usd=Decimal("0"),
                saved_cost_usd=saved_usd,
                latency_ms=latency_ms,
                ttft_ms=latency_ms if sanitized_payload.stream else None,
                redacted_prompt=safe_prompt_preview,
                redacted_response=cached_reply_preview,
            )
        )

        hit_headers = {
            "X-Gateway-Provider": hit_provider,
            "X-Gateway-Model": hit_model,
            "X-Gateway-Cache-Status": cache_outcome.status,
            "X-Gateway-Fallback-Count": "0",
            **reservation.rate_limit_headers(),
        }
        if cache_outcome.status == "HIT_SEMANTIC" and cache_outcome.similarity is not None:
            hit_headers["X-Gateway-Cache-Similarity"] = f"{cache_outcome.similarity:.4f}"

        if sanitized_payload.stream:
            meta = StreamMetadata(
                provider=hit_provider,
                model=hit_model,
                cache_status=cache_outcome.status,
                fallback_count=0,
                started_at_monotonic=started,
                ttft_ms=latency_ms,
                cost_usd=0.0,
            )
            return StreamingResponse(
                replay_response_as_sse(cache_outcome.response, meta=meta),
                media_type="text/event-stream",
                headers={
                    **hit_headers,
                    "Cache-Control": "no-cache",
                    "Connection": "keep-alive",
                    "X-Accel-Buffering": "no",
                },
            )

        hit_headers["X-Gateway-Latency-Ms"] = str(latency_ms)
        hit_headers["X-Gateway-Cost-USD"] = "0.000000"
        return JSONResponse(
            content=cache_outcome.response.model_dump(exclude_none=True, mode="json"),
            headers=hit_headers,
        )

    cache_status_label = cache_outcome.status  # "MISS" or "BYPASS"

    if sanitized_payload.stream:
        try:
            with trace_span("L6.failover.stream", {"model": payload.model}):
                stream_res = await failover.execute_stream(
                    sanitized_payload,
                    candidates,
                    max_retries_per_candidate=routing_policy.max_retries,
                    org_id=tenant.org_id,
                )
        except Exception as exc:
            await limiter.reconcile(reservation, actual_tokens=0, actual_cost_micros=0)
            await vault.destroy()
            err_status = exc.status_code if isinstance(exc, GatewayError) else 502
            err_code = exc.code if isinstance(exc, GatewayError) else "upstream_error"
            lat_ms = int((time.perf_counter() - started) * 1000)
            metrics.record_request(
                org_id=tenant.org_id,
                team_id=tenant.team_id,
                provider=primary_cand.provider,
                model=primary_cand.upstream_model,
                status_code=err_status,
                cache_status=cache_status_label,
                is_stream=True,
                latency_ms=lat_ms,
            )
            audit.enqueue(
                AuditEvent(
                    request_id=request_id,
                    org_id=tenant.org_id,
                    team_id=tenant.team_id,
                    api_key_id=tenant.key_id,
                    billing_tag=tenant.billing_tag,
                    endpoint="/v1/chat/completions",
                    requested_model=payload.model,
                    resolved_provider=primary_cand.provider,
                    resolved_model=primary_cand.upstream_model,
                    is_stream=True,
                    status_code=err_status,
                    cache_status=cache_status_label,
                    latency_ms=lat_ms,
                    redacted_prompt=safe_prompt_preview,
                    error_code=err_code,
                )
            )
            raise

        chosen = stream_res.candidate
        collected_text: list[str] = []
        stream_scanner = guardrails.create_stream_scanner(policy=guardrail_policy, vault=vault)
        metrics.active_sse_streams.inc()

        async def _on_stream_complete(usage: UsageInfo | None, partial: bool) -> float:
            try:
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
                actual_usd = micros_to_usd(actual_micros)
                await limiter.reconcile(
                    reservation,
                    actual_tokens=tot_toks,
                    actual_cost_micros=actual_micros,
                )

                output_triggered_sensitive = bool(stream_scanner.events)
                combined_text = "".join(collected_text)
                if (
                    not partial
                    and cache_outcome.eligibility.eligible
                    and not guard_in.pii_or_secret_detected
                    and not output_triggered_sensitive
                    and combined_text
                ):
                    cached_resp = CanonicalChatResponse(
                        model=chosen.upstream_model,
                        choices=[
                            ChatCompletionChoice(
                                index=0,
                                message=ChatMessage(role="assistant", content=combined_text),
                                finish_reason="stop",
                            )
                        ],
                        usage=usage
                        or UsageInfo(
                            prompt_tokens=p_toks, completion_tokens=c_toks, total_tokens=tot_toks
                        ),
                    )
                    cache_mgr.schedule_write_back(
                        eligibility=cache_outcome.eligibility,
                        tenant=tenant,
                        model_scope=cache_model_scope,
                        response=cached_resp,
                        provider=chosen.provider,
                        upstream_model=chosen.upstream_model,
                        pii_detected=False,
                    )

                total_lat = int((time.perf_counter() - started) * 1000)
                metrics.record_request(
                    org_id=tenant.org_id,
                    team_id=tenant.team_id,
                    provider=chosen.provider,
                    model=chosen.upstream_model,
                    status_code=200,
                    cache_status=cache_status_label,
                    is_stream=True,
                    latency_ms=total_lat,
                    ttft_ms=stream_res.ttft_ms,
                    prompt_tokens=p_toks,
                    completion_tokens=c_toks,
                    cost_usd=float(actual_usd),
                )
                all_reasons = [*guard_in.reasons, *stream_scanner.events] or None
                final_action = guard_in.action or ("REDACTED" if stream_scanner.events else None)
                audit.enqueue(
                    AuditEvent(
                        request_id=request_id,
                        org_id=tenant.org_id,
                        team_id=tenant.team_id,
                        api_key_id=tenant.key_id,
                        billing_tag=tenant.billing_tag,
                        endpoint="/v1/chat/completions",
                        requested_model=payload.model,
                        resolved_provider=chosen.provider,
                        resolved_model=chosen.upstream_model,
                        is_stream=True,
                        status_code=200,
                        cache_status=cache_status_label,
                        fallback_count=stream_res.fallback_count,
                        is_partial=partial,
                        guardrail_action=final_action,
                        guardrail_reasons=all_reasons,
                        prompt_tokens=p_toks,
                        completion_tokens=c_toks,
                        total_tokens=tot_toks,
                        cost_usd=actual_usd,
                        latency_ms=total_lat,
                        ttft_ms=stream_res.ttft_ms,
                        redacted_prompt=safe_prompt_preview,
                        redacted_response=(
                            None if guard_in.pii_or_secret_detected else combined_text[:500]
                        ),
                    )
                )
                return float(actual_usd)
            finally:
                metrics.active_sse_streams.dec()
                await vault.destroy()

        meta = StreamMetadata(
            provider=chosen.provider,
            model=chosen.upstream_model,
            cache_status=cache_status_label,
            fallback_count=stream_res.fallback_count,
            started_at_monotonic=started,
            ttft_ms=stream_res.ttft_ms,
        )
        sse_headers = {
            "X-Gateway-Provider": chosen.provider,
            "X-Gateway-Model": chosen.upstream_model,
            "X-Gateway-Cache-Status": cache_status_label,
            "X-Gateway-Fallback-Count": str(stream_res.fallback_count),
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
            **reservation.rate_limit_headers(),
        }
        if guard_in.action:
            sse_headers["X-Gateway-Guardrail-Action"] = guard_in.action
        return StreamingResponse(
            stream_sse_chunks(
                request,
                stream_res.chunk_iter,
                meta=meta,
                first_chunk=stream_res.first_chunk,
                on_complete=_on_stream_complete,
                collected_text_parts=collected_text,
                stream_guardrail=stream_scanner,
            ),
            media_type="text/event-stream",
            headers=sse_headers,
        )

    try:
        with trace_span("L6.failover.json", {"model": payload.model}):
            json_res = await failover.execute_json(
                sanitized_payload,
                candidates,
                max_retries_per_candidate=routing_policy.max_retries,
                org_id=tenant.org_id,
            )
    except Exception as exc:
        await limiter.reconcile(reservation, actual_tokens=0, actual_cost_micros=0)
        await vault.destroy()
        err_status = exc.status_code if isinstance(exc, GatewayError) else 502
        err_code = exc.code if isinstance(exc, GatewayError) else "upstream_error"
        lat_ms = int((time.perf_counter() - started) * 1000)
        metrics.record_request(
            org_id=tenant.org_id,
            team_id=tenant.team_id,
            provider=primary_cand.provider,
            model=primary_cand.upstream_model,
            status_code=err_status,
            cache_status=cache_status_label,
            is_stream=False,
            latency_ms=lat_ms,
        )
        audit.enqueue(
            AuditEvent(
                request_id=request_id,
                org_id=tenant.org_id,
                team_id=tenant.team_id,
                api_key_id=tenant.key_id,
                billing_tag=tenant.billing_tag,
                endpoint="/v1/chat/completions",
                requested_model=payload.model,
                resolved_provider=primary_cand.provider,
                resolved_model=primary_cand.upstream_model,
                is_stream=False,
                status_code=err_status,
                cache_status=cache_status_label,
                latency_ms=lat_ms,
                redacted_prompt=safe_prompt_preview,
                error_code=err_code,
            )
        )
        raise

    chosen = json_res.candidate
    actual_micros = pricing.calculate_cost_micros(
        chosen.provider,
        chosen.upstream_model,
        prompt_tokens=json_res.response.usage.prompt_tokens,
        completion_tokens=json_res.response.usage.completion_tokens,
    )
    actual_usd = micros_to_usd(actual_micros)
    actual_total_tokens = json_res.response.usage.total_tokens or (
        json_res.response.usage.prompt_tokens + json_res.response.usage.completion_tokens
    )
    await limiter.reconcile(
        reservation,
        actual_tokens=actual_total_tokens,
        actual_cost_micros=actual_micros,
    )

    try:
        with trace_span("L8.guardrails_out", {"org_id": tenant.org_id}):
            guard_out = guardrails.inspect_output_json(
                json_res.response,
                policy=guardrail_policy,
                vault=vault,
            )
    finally:
        await vault.destroy()

    final_response = guard_out.sanitized_response
    output_sensitive = bool(guard_out.reasons)
    if (
        cache_outcome.eligibility.eligible
        and not guard_in.pii_or_secret_detected
        and not output_sensitive
    ):
        cache_mgr.schedule_write_back(
            eligibility=cache_outcome.eligibility,
            tenant=tenant,
            model_scope=cache_model_scope,
            response=final_response,
            provider=chosen.provider,
            upstream_model=chosen.upstream_model,
            pii_detected=False,
        )

    latency_ms = int((time.perf_counter() - started) * 1000)
    combined_action = guard_out.action or guard_in.action
    all_reasons = [*guard_in.reasons, *guard_out.reasons] or None

    metrics.record_request(
        org_id=tenant.org_id,
        team_id=tenant.team_id,
        provider=chosen.provider,
        model=chosen.upstream_model,
        status_code=200,
        cache_status=cache_status_label,
        is_stream=False,
        latency_ms=latency_ms,
        prompt_tokens=json_res.response.usage.prompt_tokens,
        completion_tokens=json_res.response.usage.completion_tokens,
        cost_usd=float(actual_usd),
    )
    safe_reply_preview = (
        None
        if guard_in.pii_or_secret_detected
        else (final_response.choices[0].message.text_content()[:500] if final_response.choices else None)
    )
    audit.enqueue(
        AuditEvent(
            request_id=request_id,
            org_id=tenant.org_id,
            team_id=tenant.team_id,
            api_key_id=tenant.key_id,
            billing_tag=tenant.billing_tag,
            endpoint="/v1/chat/completions",
            requested_model=payload.model,
            resolved_provider=chosen.provider,
            resolved_model=chosen.upstream_model,
            is_stream=False,
            status_code=200,
            cache_status=cache_status_label,
            fallback_count=json_res.fallback_count,
            guardrail_action=combined_action,
            guardrail_reasons=all_reasons,
            prompt_tokens=json_res.response.usage.prompt_tokens,
            completion_tokens=json_res.response.usage.completion_tokens,
            total_tokens=actual_total_tokens,
            cost_usd=actual_usd,
            latency_ms=latency_ms,
            redacted_prompt=safe_prompt_preview,
            redacted_response=safe_reply_preview,
        )
    )

    json_headers = {
        "X-Gateway-Provider": chosen.provider,
        "X-Gateway-Model": chosen.upstream_model,
        "X-Gateway-Cache-Status": cache_status_label,
        "X-Gateway-Fallback-Count": str(json_res.fallback_count),
        "X-Gateway-Latency-Ms": str(latency_ms),
        "X-Gateway-Cost-USD": f"{actual_usd:.6f}",
        "X-Gateway-Tokens-Total": str(actual_total_tokens),
        **reservation.rate_limit_headers(),
    }
    if combined_action:
        json_headers["X-Gateway-Guardrail-Action"] = combined_action
    return JSONResponse(
        content=final_response.model_dump(exclude_none=True, mode="json"),
        headers=json_headers,
    )
