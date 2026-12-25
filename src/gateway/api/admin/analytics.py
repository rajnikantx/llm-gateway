"""Control Plane analytics summary and redacted audit log explorer APIs."""

from __future__ import annotations

import math
import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal

from fastapi import APIRouter, Query, Request
from pydantic import BaseModel, ConfigDict
from sqlalchemy import select

from gateway.api.errors import AuthorizationError, GatewayError
from gateway.auth.middleware import AnyAdminTenant
from gateway.db.models import ApiKey, RequestLog
from gateway.db.session import DatabaseManager

router = APIRouter(prefix="/admin/v1", tags=["admin-analytics"])


class ProviderBreakdown(BaseModel):
    provider: str
    requests: int
    cost_usd: float
    avg_latency_ms: float


class ModelBreakdown(BaseModel):
    provider: str
    model: str
    requests: int
    tokens: int
    cost_usd: float


class KeyBreakdown(BaseModel):
    api_key_id: str
    key_name: str
    key_prefix: str
    requests: int
    tokens: int
    cost_usd: float
    saved_cost_usd: float
    avg_latency_ms: float


class TimeseriesPoint(BaseModel):
    bucket: str
    requests: int
    cost_usd: float
    saved_cost_usd: float
    cache_hits: int


class AnalyticsSummaryResponse(BaseModel):
    hours: int
    total_requests: int
    error_requests: int
    uptime_pct: float
    total_cost_usd: float
    total_saved_cost_usd: float
    total_tokens: int
    cache_hits_exact: int
    cache_hits_semantic: int
    cache_hit_rate_pct: float
    guardrail_blocks: int
    guardrail_redactions: int
    avg_latency_ms: float
    p95_latency_ms: float
    avg_ttft_ms: float | None
    p95_ttft_ms: float | None
    by_provider: list[ProviderBreakdown]
    by_model: list[ModelBreakdown]
    by_key: list[KeyBreakdown]
    timeseries: list[TimeseriesPoint]


class RequestLogItem(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    request_id: str
    org_id: uuid.UUID
    team_id: uuid.UUID | None
    api_key_id: uuid.UUID
    api_key_name: str | None = None
    api_key_prefix: str | None = None
    billing_tag: str | None
    endpoint: str
    requested_model: str
    resolved_provider: str | None
    resolved_model: str | None
    is_stream: bool
    status_code: int
    cache_status: str
    fallback_count: int
    is_partial: bool
    guardrail_action: str | None
    guardrail_reasons: list[str] | None
    prompt_tokens: int
    completion_tokens: int
    total_tokens: int
    cost_usd: Decimal
    saved_cost_usd: Decimal
    latency_ms: int
    ttft_ms: int | None
    redacted_prompt: str | None
    redacted_response: str | None
    error_code: str | None
    created_at: datetime


def _percentile(values: list[int], pct: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    idx = min(len(ordered) - 1, max(0, math.ceil((pct / 100.0) * len(ordered)) - 1))
    return float(ordered[idx])


def _get_db(request: Request) -> DatabaseManager:
    db: DatabaseManager = request.app.state.db
    if db.session_factory is None:
        raise GatewayError("Database session factory not initialized.", status_code=503)
    return db


@router.get("/analytics/summary", response_model=AnalyticsSummaryResponse)
async def get_analytics_summary(
    request: Request,
    tenant: AnyAdminTenant,
    hours: int = Query(default=24, ge=1, le=720),
    org_id: uuid.UUID | None = None,
) -> AnalyticsSummaryResponse:
    """Compute real-time spend, cache savings, latency, TTFT, and provider/model breakdowns."""
    db = _get_db(request)
    assert db.session_factory is not None

    since = datetime.now(UTC) - timedelta(hours=hours)
    stmt = select(RequestLog).where(RequestLog.created_at >= since)

    if tenant.role == "super_admin":
        if org_id is not None:
            stmt = stmt.where(RequestLog.org_id == org_id)
    elif tenant.role == "org_admin":
        if org_id is not None and str(org_id) != tenant.org_id:
            raise AuthorizationError("Cannot view analytics for another organization.")
        stmt = stmt.where(RequestLog.org_id == uuid.UUID(tenant.org_id))
    else:
        stmt = stmt.where(RequestLog.org_id == uuid.UUID(tenant.org_id))
        if tenant.team_id:
            stmt = stmt.where(RequestLog.team_id == uuid.UUID(tenant.team_id))

    async with db.session_factory() as session:
        rows = (await session.execute(stmt)).scalars().all()
        key_ids = list({r.api_key_id for r in rows})
        key_meta: dict[uuid.UUID, tuple[str, str]] = {}
        if key_ids:
            key_rows = (
                await session.execute(select(ApiKey).where(ApiKey.id.in_(key_ids)))
            ).scalars().all()
            key_meta = {k.id: (k.name, k.key_prefix) for k in key_rows}

    total = len(rows)
    errors = sum(1 for r in rows if r.status_code >= 500)
    uptime_pct = round(((total - errors) / total) * 100.0, 2) if total > 0 else 100.0

    total_cost = sum(float(r.cost_usd) for r in rows)
    total_saved = sum(float(r.saved_cost_usd) for r in rows)
    total_tokens = sum(r.total_tokens for r in rows)
    exact_hits = sum(1 for r in rows if r.cache_status == "HIT_EXACT")
    sem_hits = sum(1 for r in rows if r.cache_status == "HIT_SEMANTIC")
    cache_hit_rate = round(((exact_hits + sem_hits) / total) * 100.0, 2) if total > 0 else 0.0

    guard_blocks = sum(1 for r in rows if r.guardrail_action == "BLOCKED")
    guard_redacts = sum(1 for r in rows if r.guardrail_action == "REDACTED")

    latencies = [r.latency_ms for r in rows]
    ttfts = [r.ttft_ms for r in rows if r.ttft_ms is not None]

    prov_acc: dict[str, list[RequestLog]] = {}
    model_acc: dict[tuple[str, str], list[RequestLog]] = {}
    key_acc: dict[uuid.UUID, list[RequestLog]] = {}
    bucket_acc: dict[str, list[RequestLog]] = {}

    for r in rows:
        prov = r.resolved_provider or "gateway"
        mod = r.resolved_model or r.requested_model
        prov_acc.setdefault(prov, []).append(r)
        model_acc.setdefault((prov, mod), []).append(r)
        key_acc.setdefault(r.api_key_id, []).append(r)
        ts = r.created_at
        if ts.tzinfo is None:
            ts = ts.replace(tzinfo=UTC)
        bucket_key = ts.strftime("%Y-%m-%d %H:00")
        bucket_acc.setdefault(bucket_key, []).append(r)

    by_provider = [
        ProviderBreakdown(
            provider=p,
            requests=len(items),
            cost_usd=round(sum(float(i.cost_usd) for i in items), 6),
            avg_latency_ms=round(sum(i.latency_ms for i in items) / len(items), 1),
        )
        for p, items in sorted(prov_acc.items(), key=lambda kv: len(kv[1]), reverse=True)
    ]

    by_model = [
        ModelBreakdown(
            provider=p,
            model=m,
            requests=len(items),
            tokens=sum(i.total_tokens for i in items),
            cost_usd=round(sum(float(i.cost_usd) for i in items), 6),
        )
        for (p, m), items in sorted(
            model_acc.items(),
            key=lambda kv: sum(float(i.cost_usd) for i in kv[1]),
            reverse=True,
        )
    ]

    by_key = [
        KeyBreakdown(
            api_key_id=str(kid),
            key_name=key_meta.get(kid, ("Deleted / System Key", "lgw_***"))[0],
            key_prefix=key_meta.get(kid, ("Deleted / System Key", "lgw_***"))[1],
            requests=len(items),
            tokens=sum(i.total_tokens for i in items),
            cost_usd=round(sum(float(i.cost_usd) for i in items), 6),
            saved_cost_usd=round(sum(float(i.saved_cost_usd) for i in items), 6),
            avg_latency_ms=round(sum(i.latency_ms for i in items) / len(items), 1),
        )
        for kid, items in sorted(
            key_acc.items(),
            key=lambda kv: (sum(float(i.cost_usd) for i in kv[1]), len(kv[1])),
            reverse=True,
        )
    ]

    timeseries = [
        TimeseriesPoint(
            bucket=b,
            requests=len(items),
            cost_usd=round(sum(float(i.cost_usd) for i in items), 6),
            saved_cost_usd=round(sum(float(i.saved_cost_usd) for i in items), 6),
            cache_hits=sum(1 for i in items if i.cache_status in ("HIT_EXACT", "HIT_SEMANTIC")),
        )
        for b, items in sorted(bucket_acc.items())
    ]

    return AnalyticsSummaryResponse(
        hours=hours,
        total_requests=total,
        error_requests=errors,
        uptime_pct=uptime_pct,
        total_cost_usd=round(total_cost, 6),
        total_saved_cost_usd=round(total_saved, 6),
        total_tokens=total_tokens,
        cache_hits_exact=exact_hits,
        cache_hits_semantic=sem_hits,
        cache_hit_rate_pct=cache_hit_rate,
        guardrail_blocks=guard_blocks,
        guardrail_redactions=guard_redacts,
        avg_latency_ms=round(sum(latencies) / total, 1) if total > 0 else 0.0,
        p95_latency_ms=_percentile(latencies, 95),
        avg_ttft_ms=round(sum(ttfts) / len(ttfts), 1) if ttfts else None,
        p95_ttft_ms=_percentile(ttfts, 95) if ttfts else None,
        by_provider=by_provider,
        by_model=by_model,
        by_key=by_key,
        timeseries=timeseries,
    )


@router.get("/logs", response_model=list[RequestLogItem])
async def list_audit_logs(
    request: Request,
    tenant: AnyAdminTenant,
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    cache_status: str | None = None,
    guardrail_action: str | None = None,
    provider: str | None = None,
    api_key_id: uuid.UUID | None = None,
) -> list[RequestLogItem]:
    """Search paginated, redacted audit & cost logs scoped to caller's org/team."""
    db = _get_db(request)
    assert db.session_factory is not None

    stmt = select(RequestLog).order_by(RequestLog.created_at.desc())
    if tenant.role != "super_admin":
        stmt = stmt.where(RequestLog.org_id == uuid.UUID(tenant.org_id))
        if tenant.role == "team_admin" and tenant.team_id:
            stmt = stmt.where(RequestLog.team_id == uuid.UUID(tenant.team_id))

    if cache_status:
        stmt = stmt.where(RequestLog.cache_status == cache_status)
    if guardrail_action:
        stmt = stmt.where(RequestLog.guardrail_action == guardrail_action)
    if provider:
        stmt = stmt.where(RequestLog.resolved_provider == provider)
    if api_key_id is not None:
        stmt = stmt.where(RequestLog.api_key_id == api_key_id)

    stmt = stmt.offset(offset).limit(limit)
    async with db.session_factory() as session:
        rows = (await session.execute(stmt)).scalars().all()
        key_ids = list({r.api_key_id for r in rows})
        key_meta: dict[uuid.UUID, tuple[str, str]] = {}
        if key_ids:
            key_rows = (
                await session.execute(select(ApiKey).where(ApiKey.id.in_(key_ids)))
            ).scalars().all()
            key_meta = {k.id: (k.name, k.key_prefix) for k in key_rows}

    items: list[RequestLogItem] = []
    for r in rows:
        item = RequestLogItem.model_validate(r)
        name_prefix = key_meta.get(r.api_key_id)
        if name_prefix is not None:
            item.api_key_name = name_prefix[0]
            item.api_key_prefix = name_prefix[1]
        items.append(item)
    return items
