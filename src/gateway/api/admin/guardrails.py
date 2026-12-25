"""Control Plane CRUD endpoints for per-org guardrail policies."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Literal

from fastapi import APIRouter, Request, status
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select

from gateway.api.errors import AuthorizationError, GatewayError
from gateway.auth.middleware import AnyAdminTenant, OrgAdminTenant
from gateway.db.models import GuardrailPolicy
from gateway.db.session import DatabaseManager

router = APIRouter(prefix="/admin/v1/guardrails/policies", tags=["admin-guardrails"])

GuardMode = Literal["OFF", "LOG_ONLY", "REDACT", "BLOCK"]
InjectionMode = Literal["OFF", "LOG_ONLY", "BLOCK"]


class GuardrailPolicyCreateRequest(BaseModel):
    org_id: uuid.UUID | None = None
    name: str = Field(min_length=2, max_length=120)
    secrets_mode: GuardMode = "REDACT"
    pii_mode: GuardMode = "REDACT"
    pii_entities: list[str] = Field(
        default_factory=lambda: ["EMAIL_ADDRESS", "PHONE_NUMBER", "US_SSN", "CREDIT_CARD", "PERSON"]
    )
    rehydrate_pii: bool = False
    injection_mode: InjectionMode = "BLOCK"
    injection_threshold: float = Field(default=0.85, ge=0.0, le=1.0)
    output_scan_enabled: bool = True
    on_ml_error: Literal["FAIL_OPEN", "FAIL_CLOSED"] = "FAIL_OPEN"


class GuardrailPolicyUpdateRequest(BaseModel):
    secrets_mode: GuardMode | None = None
    pii_mode: GuardMode | None = None
    pii_entities: list[str] | None = None
    rehydrate_pii: bool | None = None
    injection_mode: InjectionMode | None = None
    injection_threshold: float | None = Field(default=None, ge=0.0, le=1.0)
    output_scan_enabled: bool | None = None
    on_ml_error: Literal["FAIL_OPEN", "FAIL_CLOSED"] | None = None


class GuardrailPolicyResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    org_id: uuid.UUID
    name: str
    secrets_mode: str
    pii_mode: str
    pii_entities: list[str]
    rehydrate_pii: bool
    injection_mode: str
    injection_threshold: float
    output_scan_enabled: bool
    on_ml_error: str
    created_at: datetime
    updated_at: datetime


def _get_db(request: Request) -> DatabaseManager:
    db: DatabaseManager = request.app.state.db
    if db.session_factory is None:
        raise GatewayError("Database session factory not initialized.", status_code=503)
    return db


@router.post("", response_model=GuardrailPolicyResponse, status_code=status.HTTP_201_CREATED)
async def create_guardrail_policy(
    payload: GuardrailPolicyCreateRequest,
    request: Request,
    tenant: OrgAdminTenant,
) -> GuardrailPolicyResponse:
    target_org_id = payload.org_id or uuid.UUID(tenant.org_id)
    if not tenant.can_access_org(str(target_org_id)):
        raise AuthorizationError("Cannot create guardrail policy for another organization.")

    db = _get_db(request)
    assert db.session_factory is not None
    policy = GuardrailPolicy(
        org_id=target_org_id,
        name=payload.name.strip(),
        secrets_mode=payload.secrets_mode,
        pii_mode=payload.pii_mode,
        pii_entities=payload.pii_entities,
        rehydrate_pii=payload.rehydrate_pii,
        injection_mode=payload.injection_mode,
        injection_threshold=payload.injection_threshold,
        output_scan_enabled=payload.output_scan_enabled,
        on_ml_error=payload.on_ml_error,
    )
    async with db.session_factory() as session:
        session.add(policy)
        await session.commit()
        await session.refresh(policy)
    return GuardrailPolicyResponse.model_validate(policy)


@router.get("", response_model=list[GuardrailPolicyResponse])
async def list_guardrail_policies(
    request: Request,
    tenant: AnyAdminTenant,
) -> list[GuardrailPolicyResponse]:
    db = _get_db(request)
    assert db.session_factory is not None
    stmt = select(GuardrailPolicy).order_by(GuardrailPolicy.created_at.desc())
    if tenant.role != "super_admin":
        stmt = stmt.where(GuardrailPolicy.org_id == uuid.UUID(tenant.org_id))
    async with db.session_factory() as session:
        rows = (await session.execute(stmt)).scalars().all()
    return [GuardrailPolicyResponse.model_validate(r) for r in rows]


@router.patch("/{policy_id}", response_model=GuardrailPolicyResponse)
async def update_guardrail_policy(
    policy_id: uuid.UUID,
    payload: GuardrailPolicyUpdateRequest,
    request: Request,
    tenant: OrgAdminTenant,
) -> GuardrailPolicyResponse:
    db = _get_db(request)
    assert db.session_factory is not None
    async with db.session_factory() as session:
        policy = await session.get(GuardrailPolicy, policy_id)
        if policy is None:
            raise GatewayError("Guardrail policy not found.", status_code=404, code="not_found")
        if not tenant.can_access_org(str(policy.org_id)):
            raise AuthorizationError("Cannot modify guardrail policy for another organization.")
        for field, val in payload.model_dump(exclude_unset=True).items():
            setattr(policy, field, val)
        await session.commit()
        await session.refresh(policy)
    return GuardrailPolicyResponse.model_validate(policy)
