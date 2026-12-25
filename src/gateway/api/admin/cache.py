"""Control Plane endpoint for tenant-scoped cache invalidation."""

from __future__ import annotations

import uuid

from fastapi import APIRouter, Request
from pydantic import BaseModel

from gateway.api.errors import AuthorizationError
from gateway.auth.middleware import OrgAdminTenant
from gateway.cache.manager import TwoTierCacheManager

router = APIRouter(prefix="/admin/v1/cache", tags=["admin-cache"])


class CacheInvalidateRequest(BaseModel):
    org_id: uuid.UUID | None = None
    model: str | None = None


class CacheInvalidateResponse(BaseModel):
    org_id: str
    model: str | None
    exact_deleted: int
    semantic_deleted: int


@router.post("/invalidate", response_model=CacheInvalidateResponse)
async def invalidate_cache(
    payload: CacheInvalidateRequest,
    request: Request,
    tenant: OrgAdminTenant,
) -> CacheInvalidateResponse:
    """Flush Redis exact cache and pgvector semantic cache entries for an org."""
    target_org = str(payload.org_id) if payload.org_id is not None else tenant.org_id
    if not tenant.can_access_org(target_org):
        raise AuthorizationError("Cannot invalidate cache for another organization.")

    cache_mgr: TwoTierCacheManager = request.app.state.cache_manager
    counts = await cache_mgr.invalidate(target_org, model=payload.model)
    return CacheInvalidateResponse(
        org_id=target_org,
        model=payload.model,
        exact_deleted=counts["exact_deleted"],
        semantic_deleted=counts["semantic_deleted"],
    )
