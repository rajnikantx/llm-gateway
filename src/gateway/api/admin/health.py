"""Control Plane endpoints for live provider health, EWMA TTFT, and circuit breaker resets."""

from __future__ import annotations

from fastapi import APIRouter, Request
from pydantic import BaseModel

from gateway.auth.middleware import AnyAdminTenant, OrgAdminTenant
from gateway.providers.registry import ProviderRegistry
from gateway.routing.circuit_breaker import SharedCircuitBreaker

router = APIRouter(prefix="/admin/v1/providers", tags=["admin-providers"])


class ProviderHealthItem(BaseModel):
    provider: str
    model: str
    state: str
    fail_count: int
    opened_at_ms: int
    ewma_ttft_ms: float | None
    samples: int


class CircuitResetResponse(BaseModel):
    provider: str
    model: str
    state: str = "CLOSED"


@router.get("/health", response_model=list[ProviderHealthItem])
async def get_providers_health(
    request: Request,
    _tenant: AnyAdminTenant,
) -> list[ProviderHealthItem]:
    """Return live Redis circuit breaker state and EWMA TTFT across all registered models."""
    registry: ProviderRegistry = request.app.state.provider_registry
    cb: SharedCircuitBreaker = request.app.state.circuit_breaker

    items: list[ProviderHealthItem] = []
    catalog = registry.list_models()
    for model_info in catalog.data:
        provider, model_name = model_info.id.split("/", 1)
        snap = await cb.get_status(provider, model_name)
        items.append(
            ProviderHealthItem(
                provider=snap.provider,
                model=snap.model,
                state=snap.state,
                fail_count=snap.fail_count,
                opened_at_ms=snap.opened_at_ms,
                ewma_ttft_ms=snap.ewma_ttft_ms,
                samples=snap.samples,
            )
        )
    return items


@router.post("/{provider}/{model:path}/circuit/reset", response_model=CircuitResetResponse)
async def reset_provider_circuit(
    provider: str,
    model: str,
    request: Request,
    _tenant: OrgAdminTenant,
) -> CircuitResetResponse:
    """Manually reset a provider/model circuit breaker back to CLOSED."""
    cb: SharedCircuitBreaker = request.app.state.circuit_breaker
    await cb.reset(provider.lower(), model)
    return CircuitResetResponse(provider=provider.lower(), model=model, state="CLOSED")
