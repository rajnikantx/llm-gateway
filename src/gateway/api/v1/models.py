"""GET /v1/models endpoint listing available models across registered providers."""

from __future__ import annotations

from fastapi import APIRouter, Request

from gateway.auth.middleware import ModelsTenant
from gateway.providers.base import ModelListResponse
from gateway.providers.registry import ProviderRegistry

router = APIRouter(prefix="/v1", tags=["data-plane"])


@router.get("/models", response_model=ModelListResponse)
async def list_models(
    request: Request,
    tenant: ModelsTenant,
) -> ModelListResponse:
    """Return OpenAI-compatible model catalog permitted for this caller."""
    registry: ProviderRegistry = request.app.state.provider_registry
    allowed = set(tenant.allowed_models) if tenant.allowed_models is not None else None
    if allowed is not None and "*" in allowed:
        allowed = None
    return registry.list_models(allowed_models=allowed)
