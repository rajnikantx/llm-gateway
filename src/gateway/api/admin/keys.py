"""Control Plane CRUD endpoints for virtual API key lifecycle (create, list, rotate, revoke)."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Literal

from fastapi import APIRouter, Request, status
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select

from gateway.api.errors import AuthorizationError, BadRequestError, GatewayError
from gateway.auth.crypto import KeyKind, generate_virtual_key, hash_virtual_key
from gateway.auth.key_store import ApiKeyStore
from gateway.auth.middleware import AnyAdminTenant
from gateway.core.context import RoleType
from gateway.db.models import ApiKey, Organization, Team
from gateway.db.session import DatabaseManager

router = APIRouter(prefix="/admin/v1/keys", tags=["admin-keys"])

_ROLE_RANK: dict[str, int] = {
    "readonly": 1,
    "developer": 2,
    "team_admin": 3,
    "org_admin": 4,
    "super_admin": 5,
}


class KeyCreateRequest(BaseModel):
    org_id: uuid.UUID | None = None
    team_id: uuid.UUID | None = None
    name: str = Field(min_length=2, max_length=120)
    role: RoleType = "developer"
    scopes: list[str] | None = None
    allowed_models: list[str] | None = None
    rpm_limit: int = Field(default=60, ge=0)
    tpm_limit: int = Field(default=100000, ge=0)
    daily_budget_usd: Decimal | None = Field(default=None, ge=0)
    monthly_budget_usd: Decimal | None = Field(default=None, ge=0)
    billing_tag: str | None = None
    expires_in_seconds: int | None = Field(default=None, ge=60)


class KeyRotateRequest(BaseModel):
    grace_period_seconds: int = Field(default=3600, ge=0, le=604800)


class KeySummaryResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    org_id: uuid.UUID
    team_id: uuid.UUID | None
    name: str
    key_prefix: str
    role: str
    scopes: list[str]
    allowed_models: list[str] | None
    rpm_limit: int
    tpm_limit: int
    daily_budget_usd: Decimal | None
    monthly_budget_usd: Decimal | None
    billing_tag: str | None
    is_active: bool
    expires_at: datetime | None
    revoked_at: datetime | None
    created_at: datetime


class KeyCreatedResponse(KeySummaryResponse):
    """Returned ONCE on key creation or rotation — contains the raw virtual key."""

    api_key: str


class KeyRotatedResponse(BaseModel):
    new_key: KeyCreatedResponse
    old_key_id: uuid.UUID
    old_key_expires_at: datetime


class KeyRevokedResponse(BaseModel):
    id: uuid.UUID
    status: Literal["revoked"] = "revoked"
    revoked_at: datetime


def _get_db(request: Request) -> DatabaseManager:
    db: DatabaseManager = request.app.state.db
    if db.session_factory is None:
        raise GatewayError("Database session factory not initialized.", status_code=503)
    return db


def _key_kind_for_role(role: str) -> KeyKind:
    return "admin" if role in ("super_admin", "org_admin", "team_admin") else "live"


def _default_scopes_for_role(role: str) -> list[str]:
    if role in ("super_admin", "org_admin", "team_admin"):
        return ["admin", "chat", "embeddings", "models"]
    if role == "readonly":
        return ["models"]
    return ["chat", "embeddings", "models"]


@router.post("", response_model=KeyCreatedResponse, status_code=status.HTTP_201_CREATED)
async def create_key(
    payload: KeyCreateRequest,
    request: Request,
    tenant: AnyAdminTenant,
) -> KeyCreatedResponse:
    target_org_id = payload.org_id or uuid.UUID(tenant.org_id)
    if not tenant.can_access_org(str(target_org_id)):
        raise AuthorizationError("Cannot create API keys for another organization.")

    # Prevent privilege escalation: caller cannot mint a role higher than their own
    if _ROLE_RANK[payload.role] > _ROLE_RANK[tenant.role]:
        raise AuthorizationError(
            f"Role '{tenant.role}' cannot mint a key with higher role '{payload.role}'.",
            code="privilege_escalation_denied",
        )

    target_team_id = payload.team_id
    if tenant.role == "team_admin":
        if not tenant.team_id:
            raise AuthorizationError("Team admin key is not bound to a team.")
        if target_team_id is not None and str(target_team_id) != tenant.team_id:
            raise AuthorizationError("Team admin can only mint keys within their own team.")
        target_team_id = uuid.UUID(tenant.team_id)

    db = _get_db(request)
    assert db.session_factory is not None
    settings = request.app.state.settings

    raw_key, display_prefix = generate_virtual_key(_key_kind_for_role(payload.role))
    key_hash = hash_virtual_key(raw_key, settings.gateway_key_pepper)
    expires_at = (
        datetime.now(UTC) + timedelta(seconds=payload.expires_in_seconds)
        if payload.expires_in_seconds is not None
        else None
    )

    async with db.session_factory() as session:
        org = await session.get(Organization, target_org_id)
        if org is None:
            raise BadRequestError("Target organization does not exist.", code="org_not_found")
        if target_team_id is not None:
            team = await session.get(Team, target_team_id)
            if team is None or team.org_id != target_org_id:
                raise BadRequestError(
                    "Target team does not exist in this organization.", code="team_not_found"
                )

        record = ApiKey(
            org_id=target_org_id,
            team_id=target_team_id,
            name=payload.name.strip(),
            key_prefix=display_prefix,
            key_hash=key_hash,
            role=payload.role,
            scopes=payload.scopes or _default_scopes_for_role(payload.role),
            allowed_models=payload.allowed_models,
            rpm_limit=payload.rpm_limit,
            tpm_limit=payload.tpm_limit,
            daily_budget_usd=payload.daily_budget_usd,
            monthly_budget_usd=payload.monthly_budget_usd,
            billing_tag=payload.billing_tag,
            expires_at=expires_at,
        )
        session.add(record)
        await session.commit()
        await session.refresh(record)

    summary = KeySummaryResponse.model_validate(record)
    return KeyCreatedResponse(**summary.model_dump(), api_key=raw_key)


@router.get("", response_model=list[KeySummaryResponse])
async def list_keys(
    request: Request,
    tenant: AnyAdminTenant,
    org_id: uuid.UUID | None = None,
) -> list[KeySummaryResponse]:
    db = _get_db(request)
    assert db.session_factory is not None

    stmt = select(ApiKey).order_by(ApiKey.created_at.desc())
    if tenant.role == "super_admin":
        if org_id is not None:
            stmt = stmt.where(ApiKey.org_id == org_id)
    elif tenant.role == "org_admin":
        if org_id is not None and str(org_id) != tenant.org_id:
            raise AuthorizationError("Cannot list API keys for another organization.")
        stmt = stmt.where(ApiKey.org_id == uuid.UUID(tenant.org_id))
    else:
        stmt = stmt.where(ApiKey.org_id == uuid.UUID(tenant.org_id))
        if tenant.team_id:
            stmt = stmt.where(ApiKey.team_id == uuid.UUID(tenant.team_id))

    async with db.session_factory() as session:
        rows = (await session.execute(stmt)).scalars().all()
    return [KeySummaryResponse.model_validate(r) for r in rows]


@router.post("/{key_id}/rotate", response_model=KeyRotatedResponse)
async def rotate_key(
    key_id: uuid.UUID,
    payload: KeyRotateRequest,
    request: Request,
    tenant: AnyAdminTenant,
) -> KeyRotatedResponse:
    db = _get_db(request)
    assert db.session_factory is not None
    settings = request.app.state.settings
    key_store: ApiKeyStore = request.app.state.key_store

    async with db.session_factory() as session:
        old_record = await session.get(ApiKey, key_id)
        if old_record is None:
            raise GatewayError("API key not found.", status_code=404, code="not_found")
        if not tenant.can_access_team(
            str(old_record.org_id),
            str(old_record.team_id) if old_record.team_id else None,
        ):
            raise AuthorizationError("Cannot rotate an API key outside your scope.")
        if not old_record.is_active or old_record.revoked_at is not None:
            raise BadRequestError("Cannot rotate a revoked API key.", code="key_already_revoked")

        now = datetime.now(UTC)
        old_expires_at = now + timedelta(seconds=payload.grace_period_seconds)
        old_record.expires_at = old_expires_at
        if payload.grace_period_seconds == 0:
            old_record.is_active = False
            old_record.revoked_at = now

        raw_new_key, display_prefix = generate_virtual_key(_key_kind_for_role(old_record.role))
        new_hash = hash_virtual_key(raw_new_key, settings.gateway_key_pepper)
        new_record = ApiKey(
            org_id=old_record.org_id,
            team_id=old_record.team_id,
            name=old_record.name,
            key_prefix=display_prefix,
            key_hash=new_hash,
            role=old_record.role,
            scopes=list(old_record.scopes),
            allowed_models=list(old_record.allowed_models)
            if old_record.allowed_models is not None
            else None,
            rpm_limit=old_record.rpm_limit,
            tpm_limit=old_record.tpm_limit,
            daily_budget_usd=old_record.daily_budget_usd,
            monthly_budget_usd=old_record.monthly_budget_usd,
            guardrail_policy_id=old_record.guardrail_policy_id,
            routing_policy_id=old_record.routing_policy_id,
            billing_tag=old_record.billing_tag,
        )
        session.add(new_record)
        old_hash = old_record.key_hash
        await session.commit()
        await session.refresh(new_record)

    # Evict old key cache entry immediately so updated expires_at / revocation takes effect now
    await key_store.invalidate(old_hash)

    summary = KeySummaryResponse.model_validate(new_record)
    return KeyRotatedResponse(
        new_key=KeyCreatedResponse(**summary.model_dump(), api_key=raw_new_key),
        old_key_id=key_id,
        old_key_expires_at=old_expires_at,
    )


@router.delete("/{key_id}", response_model=KeyRevokedResponse)
async def revoke_key(
    key_id: uuid.UUID,
    request: Request,
    tenant: AnyAdminTenant,
) -> KeyRevokedResponse:
    db = _get_db(request)
    assert db.session_factory is not None
    key_store: ApiKeyStore = request.app.state.key_store

    async with db.session_factory() as session:
        record = await session.get(ApiKey, key_id)
        if record is None:
            raise GatewayError("API key not found.", status_code=404, code="not_found")
        if not tenant.can_access_team(
            str(record.org_id),
            str(record.team_id) if record.team_id else None,
        ):
            raise AuthorizationError("Cannot revoke an API key outside your scope.")

        now = datetime.now(UTC)
        record.is_active = False
        record.revoked_at = now
        key_hash = record.key_hash
        await session.commit()

    # Immediate Redis cache eviction guarantees instant 401 on the very next request
    await key_store.invalidate(key_hash)
    return KeyRevokedResponse(id=key_id, revoked_at=now)
