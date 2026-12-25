"""Control Plane CRUD endpoints for per-org routing policies."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Literal

from fastapi import APIRouter, Request, status
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select

from gateway.api.errors import AuthorizationError, GatewayError
from gateway.auth.middleware import AnyAdminTenant, OrgAdminTenant
from gateway.db.models import RoutingPolicy
from gateway.db.session import DatabaseManager

router = APIRouter(prefix="/admin/v1/routing/policies", tags=["admin-routing"])


class RoutingPolicyCreateRequest(BaseModel):
    org_id: uuid.UUID | None = None
    name: str = Field(min_length=2, max_length=120)
    strategy: Literal["direct", "alias", "latency", "cost"] = "direct"
    aliases: dict[str, list[str]] = Field(default_factory=dict)
    fallback_chains: dict[str, list[str]] = Field(default_factory=dict)
    max_retries: int = Field(default=2, ge=1, le=5)
    timeout_ms: int = Field(default=30000, ge=1000, le=300000)


class RoutingPolicyUpdateRequest(BaseModel):
    strategy: Literal["direct", "alias", "latency", "cost"] | None = None
    aliases: dict[str, list[str]] | None = None
    fallback_chains: dict[str, list[str]] | None = None
    max_retries: int | None = Field(default=None, ge=1, le=5)
    timeout_ms: int | None = Field(default=None, ge=1000, le=300000)


class RoutingPolicyResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    org_id: uuid.UUID
    name: str
    strategy: str
    aliases: dict[str, list[str]]
    fallback_chains: dict[str, list[str]]
    max_retries: int
    timeout_ms: int
    created_at: datetime
    updated_at: datetime


def _get_db(request: Request) -> DatabaseManager:
    db: DatabaseManager = request.app.state.db
    if db.session_factory is None:
        raise GatewayError("Database session factory not initialized.", status_code=503)
    return db


@router.post("", response_model=RoutingPolicyResponse, status_code=status.HTTP_201_CREATED)
async def create_routing_policy(
    payload: RoutingPolicyCreateRequest,
    request: Request,
    tenant: OrgAdminTenant,
) -> RoutingPolicyResponse:
    target_org_id = payload.org_id or uuid.UUID(tenant.org_id)
    if not tenant.can_access_org(str(target_org_id)):
        raise AuthorizationError("Cannot create routing policy for another organization.")

    db = _get_db(request)
    assert db.session_factory is not None
    policy = RoutingPolicy(
        org_id=target_org_id,
        name=payload.name.strip(),
        strategy=payload.strategy,
        aliases=payload.aliases,
        fallback_chains=payload.fallback_chains,
        max_retries=payload.max_retries,
        timeout_ms=payload.timeout_ms,
    )
    async with db.session_factory() as session:
        session.add(policy)
        await session.commit()
        await session.refresh(policy)
    return RoutingPolicyResponse.model_validate(policy)


@router.get("", response_model=list[RoutingPolicyResponse])
async def list_routing_policies(
    request: Request,
    tenant: AnyAdminTenant,
) -> list[RoutingPolicyResponse]:
    db = _get_db(request)
    assert db.session_factory is not None
    stmt = select(RoutingPolicy).order_by(RoutingPolicy.created_at.desc())
    if tenant.role != "super_admin":
        stmt = stmt.where(RoutingPolicy.org_id == uuid.UUID(tenant.org_id))
    async with db.session_factory() as session:
        rows = (await session.execute(stmt)).scalars().all()
    return [RoutingPolicyResponse.model_validate(r) for r in rows]


@router.patch("/{policy_id}", response_model=RoutingPolicyResponse)
async def update_routing_policy(
    policy_id: uuid.UUID,
    payload: RoutingPolicyUpdateRequest,
    request: Request,
    tenant: OrgAdminTenant,
) -> RoutingPolicyResponse:
    db = _get_db(request)
    assert db.session_factory is not None
    async with db.session_factory() as session:
        policy = await session.get(RoutingPolicy, policy_id)
        if policy is None:
            raise GatewayError("Routing policy not found.", status_code=404, code="not_found")
        if not tenant.can_access_org(str(policy.org_id)):
            raise AuthorizationError("Cannot modify routing policy for another organization.")
        for field, val in payload.model_dump(exclude_unset=True).items():
            setattr(policy, field, val)
        await session.commit()
        await session.refresh(policy)
    return RoutingPolicyResponse.model_validate(policy)
