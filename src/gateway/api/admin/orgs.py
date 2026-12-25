"""Control Plane CRUD endpoints for organizations and teams."""

from __future__ import annotations

import uuid
from datetime import datetime
from decimal import Decimal

from fastapi import APIRouter, Request, status
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from gateway.api.errors import AuthorizationError, BadRequestError, GatewayError
from gateway.auth.middleware import AnyAdminTenant, OrgAdminTenant, SuperAdminTenant
from gateway.db.models import Organization, Team
from gateway.db.session import DatabaseManager

router = APIRouter(prefix="/admin/v1/orgs", tags=["admin-orgs"])


class OrgCreateRequest(BaseModel):
    name: str = Field(min_length=2, max_length=120)
    daily_budget_usd: Decimal | None = Field(default=None, ge=0)
    monthly_budget_usd: Decimal | None = Field(default=None, ge=0)
    alert_webhook_url: str | None = None
    store_log_previews: bool = True


class OrgUpdateRequest(BaseModel):
    daily_budget_usd: Decimal | None = Field(default=None, ge=0)
    monthly_budget_usd: Decimal | None = Field(default=None, ge=0)
    alert_webhook_url: str | None = None
    store_log_previews: bool | None = None


class OrgResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    name: str
    daily_budget_usd: Decimal | None
    monthly_budget_usd: Decimal | None
    alert_webhook_url: str | None
    store_log_previews: bool
    created_at: datetime


class TeamCreateRequest(BaseModel):
    name: str = Field(min_length=2, max_length=120)
    daily_budget_usd: Decimal | None = Field(default=None, ge=0)
    monthly_budget_usd: Decimal | None = Field(default=None, ge=0)


class TeamResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    org_id: uuid.UUID
    name: str
    daily_budget_usd: Decimal | None
    monthly_budget_usd: Decimal | None
    created_at: datetime


def _get_db(request: Request) -> DatabaseManager:
    db: DatabaseManager = request.app.state.db
    if db.session_factory is None:
        raise GatewayError("Database session factory not initialized.", status_code=503)
    return db


@router.post("", response_model=OrgResponse, status_code=status.HTTP_201_CREATED)
async def create_org(
    payload: OrgCreateRequest,
    request: Request,
    _tenant: SuperAdminTenant,
) -> OrgResponse:
    db = _get_db(request)
    assert db.session_factory is not None
    org = Organization(
        name=payload.name.strip(),
        daily_budget_usd=payload.daily_budget_usd,
        monthly_budget_usd=payload.monthly_budget_usd,
        alert_webhook_url=payload.alert_webhook_url,
        store_log_previews=payload.store_log_previews,
    )
    async with db.session_factory() as session:
        session.add(org)
        try:
            await session.commit()
        except IntegrityError as exc:
            await session.rollback()
            raise BadRequestError(
                f"Organization '{payload.name}' already exists.",
                code="org_already_exists",
                param="name",
            ) from exc
        await session.refresh(org)
    return OrgResponse.model_validate(org)


@router.get("", response_model=list[OrgResponse])
async def list_orgs(
    request: Request,
    tenant: AnyAdminTenant,
) -> list[OrgResponse]:
    db = _get_db(request)
    assert db.session_factory is not None
    async with db.session_factory() as session:
        stmt = select(Organization).order_by(Organization.created_at.desc())
        if tenant.role != "super_admin":
            stmt = stmt.where(Organization.id == uuid.UUID(tenant.org_id))
        rows = (await session.execute(stmt)).scalars().all()
    return [OrgResponse.model_validate(r) for r in rows]


@router.get("/{org_id}", response_model=OrgResponse)
async def get_org(
    org_id: uuid.UUID,
    request: Request,
    tenant: AnyAdminTenant,
) -> OrgResponse:
    if not tenant.can_access_org(str(org_id)):
        raise AuthorizationError("Cannot access another organization.")
    db = _get_db(request)
    assert db.session_factory is not None
    async with db.session_factory() as session:
        org = await session.get(Organization, org_id)
    if org is None:
        raise GatewayError("Organization not found.", status_code=404, code="not_found")
    return OrgResponse.model_validate(org)


@router.patch("/{org_id}", response_model=OrgResponse)
async def update_org(
    org_id: uuid.UUID,
    payload: OrgUpdateRequest,
    request: Request,
    tenant: OrgAdminTenant,
) -> OrgResponse:
    if not tenant.can_access_org(str(org_id)):
        raise AuthorizationError("Cannot modify another organization.")
    db = _get_db(request)
    assert db.session_factory is not None
    async with db.session_factory() as session:
        org = await session.get(Organization, org_id)
        if org is None:
            raise GatewayError("Organization not found.", status_code=404, code="not_found")
        updates = payload.model_dump(exclude_unset=True)
        for field, value in updates.items():
            setattr(org, field, value)
        await session.commit()
        await session.refresh(org)
    return OrgResponse.model_validate(org)


@router.post("/{org_id}/teams", response_model=TeamResponse, status_code=status.HTTP_201_CREATED)
async def create_team(
    org_id: uuid.UUID,
    payload: TeamCreateRequest,
    request: Request,
    tenant: OrgAdminTenant,
) -> TeamResponse:
    if not tenant.can_access_org(str(org_id)):
        raise AuthorizationError("Cannot create teams in another organization.")
    db = _get_db(request)
    assert db.session_factory is not None
    async with db.session_factory() as session:
        org = await session.get(Organization, org_id)
        if org is None:
            raise GatewayError("Organization not found.", status_code=404, code="not_found")
        team = Team(
            org_id=org_id,
            name=payload.name.strip(),
            daily_budget_usd=payload.daily_budget_usd,
            monthly_budget_usd=payload.monthly_budget_usd,
        )
        session.add(team)
        try:
            await session.commit()
        except IntegrityError as exc:
            await session.rollback()
            raise BadRequestError(
                f"Team '{payload.name}' already exists in this organization.",
                code="team_already_exists",
                param="name",
            ) from exc
        await session.refresh(team)
    return TeamResponse.model_validate(team)


@router.get("/{org_id}/teams", response_model=list[TeamResponse])
async def list_teams(
    org_id: uuid.UUID,
    request: Request,
    tenant: AnyAdminTenant,
) -> list[TeamResponse]:
    if not tenant.can_access_org(str(org_id)):
        raise AuthorizationError("Cannot list teams for another organization.")
    db = _get_db(request)
    assert db.session_factory is not None
    async with db.session_factory() as session:
        stmt = select(Team).where(Team.org_id == org_id).order_by(Team.created_at.desc())
        if tenant.role == "team_admin" and tenant.team_id:
            stmt = stmt.where(Team.id == uuid.UUID(tenant.team_id))
        rows = (await session.execute(stmt)).scalars().all()
    return [TeamResponse.model_validate(r) for r in rows]
