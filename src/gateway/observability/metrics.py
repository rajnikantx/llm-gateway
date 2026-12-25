"""Multiprocess-safe Prometheus metrics registry and /metrics endpoint."""

from __future__ import annotations

import os

from fastapi import APIRouter, Request, Response
from prometheus_client import (
    CONTENT_TYPE_LATEST,
    CollectorRegistry,
    Counter,
    Gauge,
    Histogram,
    generate_latest,
    multiprocess,
)

router = APIRouter(tags=["observability"])


class GatewayMetrics:
    """Encapsulates all Prometheus metrics on an isolated CollectorRegistry."""

    def __init__(self) -> None:
        self.registry = CollectorRegistry()
        mp_dir = os.environ.get("PROMETHEUS_MULTIPROC_DIR")
        if mp_dir:
            try:
                os.makedirs(mp_dir, exist_ok=True)
            except OSError:
                fallback_dir = "/tmp/prom"
                os.makedirs(fallback_dir, exist_ok=True)
                os.environ["PROMETHEUS_MULTIPROC_DIR"] = fallback_dir
        self._multiprocess = bool(os.environ.get("PROMETHEUS_MULTIPROC_DIR"))

        self.requests_total = Counter(
            "gateway_requests_total",
            "Total requests handled by the LLM Gateway",
            ["org_id", "provider", "model", "status", "cache_status"],
            registry=self.registry,
        )
        self.request_duration_seconds = Histogram(
            "gateway_request_duration_seconds",
            "End-to-end request duration in seconds",
            ["provider", "model", "cache_status", "is_stream"],
            buckets=(0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0, 15.0, 60.0),
            registry=self.registry,
        )
        self.ttft_seconds = Histogram(
            "gateway_ttft_seconds",
            "Time-to-first-token for streaming responses in seconds",
            ["provider", "model"],
            buckets=(0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0, 15.0),
            registry=self.registry,
        )
        self.tokens_total = Counter(
            "gateway_tokens_total",
            "Total tokens processed by provider, model, and direction",
            ["org_id", "team_id", "provider", "model", "type"],
            registry=self.registry,
        )
        self.cost_usd_total = Counter(
            "gateway_cost_usd_total",
            "Total upstream LLM spend in USD",
            ["org_id", "team_id", "provider", "model"],
            registry=self.registry,
        )
        self.cache_savings_usd_total = Counter(
            "gateway_cache_savings_usd_total",
            "Estimated USD saved by two-tier caching",
            ["org_id", "tier"],
            registry=self.registry,
        )
        self.guardrail_events_total = Counter(
            "gateway_guardrail_events_total",
            "Guardrail blocks, redactions, and flags",
            ["org_id", "stage", "category", "action"],
            registry=self.registry,
        )
        self.circuit_breaker_state = Gauge(
            "gateway_circuit_breaker_state",
            "Provider circuit breaker state (0=CLOSED, 1=OPEN, 2=HALF_OPEN)",
            ["provider", "model"],
            registry=self.registry,
        )
        self.active_sse_streams = Gauge(
            "gateway_active_sse_streams",
            "Current number of active SSE streaming connections",
            registry=self.registry,
        )

    def record_request(
        self,
        *,
        org_id: str,
        team_id: str | None,
        provider: str,
        model: str,
        status_code: int,
        cache_status: str,
        is_stream: bool,
        latency_ms: int,
        ttft_ms: int | None = None,
        prompt_tokens: int = 0,
        completion_tokens: int = 0,
        cost_usd: float = 0.0,
        saved_cost_usd: float = 0.0,
    ) -> None:
        team_label = team_id or "none"
        self.requests_total.labels(
            org_id=org_id,
            provider=provider,
            model=model,
            status=str(status_code),
            cache_status=cache_status,
        ).inc()
        self.request_duration_seconds.labels(
            provider=provider,
            model=model,
            cache_status=cache_status,
            is_stream=str(is_stream).lower(),
        ).observe(max(0.0, latency_ms / 1000.0))

        if ttft_ms is not None:
            self.ttft_seconds.labels(provider=provider, model=model).observe(
                max(0.0, ttft_ms / 1000.0)
            )
        if prompt_tokens > 0:
            self.tokens_total.labels(
                org_id=org_id, team_id=team_label, provider=provider, model=model, type="prompt"
            ).inc(prompt_tokens)
        if completion_tokens > 0:
            self.tokens_total.labels(
                org_id=org_id, team_id=team_label, provider=provider, model=model, type="completion"
            ).inc(completion_tokens)
        if cost_usd > 0.0:
            self.cost_usd_total.labels(
                org_id=org_id, team_id=team_label, provider=provider, model=model
            ).inc(cost_usd)
        if saved_cost_usd > 0.0 and cache_status in ("HIT_EXACT", "HIT_SEMANTIC"):
            tier = "exact" if cache_status == "HIT_EXACT" else "semantic"
            self.cache_savings_usd_total.labels(org_id=org_id, tier=tier).inc(saved_cost_usd)

    def record_guardrail(
        self, *, org_id: str, stage: str, category: str, action: str
    ) -> None:
        self.guardrail_events_total.labels(
            org_id=org_id, stage=stage, category=category, action=action
        ).inc()

    def render(self) -> bytes:
        if self._multiprocess:
            mp_registry = CollectorRegistry()
            multiprocess.MultiProcessCollector(mp_registry)  # type: ignore[no-untyped-call]
            return bytes(generate_latest(mp_registry))
        return bytes(generate_latest(self.registry))


@router.get("/metrics", include_in_schema=False)
async def prometheus_metrics(request: Request) -> Response:
    """Expose Prometheus scrape endpoint."""
    metrics: GatewayMetrics = request.app.state.metrics
    return Response(content=metrics.render(), media_type=CONTENT_TYPE_LATEST)
