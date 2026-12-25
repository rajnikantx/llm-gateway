"""Self-serve SaaS authentication routes: Sign Up, Log In, and Current User."""

from __future__ import annotations

import secrets
import uuid
from datetime import datetime
from decimal import Decimal
from typing import Annotated

from fastapi import APIRouter, Depends, Request, status
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select

from gateway.api.errors import AuthenticationError, BadRequestError, GatewayError
from gateway.auth.crypto import generate_virtual_key, hash_virtual_key
from gateway.auth.jwt_auth import (
    create_access_token,
    decode_access_token,
    hash_password,
    verify_password,
)
from gateway.auth.middleware import extract_bearer_token
from gateway.db.models import ApiKey, GuardrailPolicy, Organization, RoutingPolicy, User
from gateway.db.session import DatabaseManager

router = APIRouter(prefix="/auth", tags=["auth"])


class SignupRequest(BaseModel):
    name: str = Field(min_length=2, max_length=120)
    email: str = Field(min_length=5, max_length=254)
    password: str = Field(min_length=8, max_length=128)
    org_name: str | None = Field(default=None, max_length=120)


class LoginRequest(BaseModel):
    email: str = Field(min_length=3, max_length=254)
    password: str = Field(min_length=1, max_length=128)


class UserSummary(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    email: str
    name: str
    role: str
    org_id: uuid.UUID
    created_at: datetime


class OrgInfo(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    name: str
    created_at: datetime


class AuthResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"
    user: UserSummary
    org: OrgInfo
    starter_api_key: str | None = None


class MeResponse(BaseModel):
    user: UserSummary
    org: OrgInfo


def _get_db(request: Request) -> DatabaseManager:
    db: DatabaseManager = request.app.state.db
    if db.session_factory is None:
        raise GatewayError("Database session factory not initialized.", status_code=503)
    return db


def _normalize_email(email: str) -> str:
    cleaned = email.strip().lower()
    if "@" not in cleaned or "." not in cleaned.split("@", 1)[-1]:
        raise BadRequestError("Please enter a valid email address.", code="invalid_email")
    return cleaned


@router.post("/signup", response_model=AuthResponse, status_code=status.HTTP_201_CREATED)
async def signup(payload: SignupRequest, request: Request) -> AuthResponse:
    """Register a new SaaS account, auto-provision an Organization, policies, and starter key."""
    db = _get_db(request)
    assert db.session_factory is not None
    settings = request.app.state.settings

    email = _normalize_email(payload.email)
    display_name = payload.name.strip()
    desired_org_name = (payload.org_name or "").strip() or f"{display_name}'s Workspace"

    async with db.session_factory() as session:
        existing_user = (
            await session.execute(select(User).where(User.email == email))
        ).scalar_one_or_none()
        if existing_user is not None:
            raise BadRequestError(
                "An account with this email is already registered.",
                code="email_already_registered",
            )

        # Ensure organization name uniqueness cleanly without blocking signup
        org_name = desired_org_name
        existing_org = (
            await session.execute(select(Organization).where(Organization.name == org_name))
        ).scalar_one_or_none()
        if existing_org is not None:
            org_name = f"{desired_org_name} ({secrets.token_hex(2)})"

        org = Organization(
            name=org_name,
            monthly_budget_usd=Decimal("100.0000"),
            daily_budget_usd=Decimal("25.0000"),
        )
        session.add(org)
        await session.flush()

        user = User(
            email=email,
            password_hash=hash_password(payload.password),
            name=display_name,
            org_id=org.id,
            role="org_admin",
        )
        session.add(user)

        guardrail_policy = GuardrailPolicy(
            org_id=org.id,
            name="Default Guardrails",
            secrets_mode="REDACT",
            pii_mode="REDACT",
            rehydrate_pii=False,
            injection_mode="BLOCK",
        )
        routing_policy = RoutingPolicy(
            org_id=org.id,
            name="Default Routing",
            strategy="direct",
            max_retries=2,
            timeout_ms=30000,
        )
        session.add_all([guardrail_policy, routing_policy])
        await session.flush()

        raw_live_key, display_prefix = generate_virtual_key("live")
        starter_key = ApiKey(
            org_id=org.id,
            name="Starter Playground Key",
            key_prefix=display_prefix,
            key_hash=hash_virtual_key(raw_live_key, settings.gateway_key_pepper),
            role="developer",
            scopes=["chat", "embeddings", "models"],
            rpm_limit=120,
            tpm_limit=200000,
            daily_budget_usd=Decimal("10.0000"),
            guardrail_policy_id=guardrail_policy.id,
            routing_policy_id=routing_policy.id,
            billing_tag="starter",
        )
        session.add(starter_key)
        await session.commit()
        await session.refresh(org)
        await session.refresh(user)

    token = create_access_token(
        user_id=str(user.id),
        email=user.email,
        name=user.name,
        org_id=str(org.id),
        role=user.role,
        secret=settings.jwt_secret_key,
        expiry_hours=settings.jwt_expiry_hours,
    )
    return AuthResponse(
        access_token=token,
        user=UserSummary.model_validate(user),
        org=OrgInfo.model_validate(org),
        starter_api_key=raw_live_key,
    )


@router.post("/login", response_model=AuthResponse)
async def login(payload: LoginRequest, request: Request) -> AuthResponse:
    """Authenticate with email and password and issue a Dashboard JWT session token."""
    db = _get_db(request)
    assert db.session_factory is not None
    settings = request.app.state.settings

    email = payload.email.strip().lower()
    async with db.session_factory() as session:
        user = (
            await session.execute(select(User).where(User.email == email))
        ).scalar_one_or_none()
        if user is None or not user.is_active or not verify_password(payload.password, user.password_hash):
            raise AuthenticationError("Invalid email or password.")
        org = await session.get(Organization, user.org_id)
        if org is None:
            raise AuthenticationError("User organization not found.")

    token = create_access_token(
        user_id=str(user.id),
        email=user.email,
        name=user.name,
        org_id=str(org.id),
        role=user.role,
        secret=settings.jwt_secret_key,
        expiry_hours=settings.jwt_expiry_hours,
    )
    return AuthResponse(
        access_token=token,
        user=UserSummary.model_validate(user),
        org=OrgInfo.model_validate(org),
    )


async def _require_jwt_user(request: Request) -> tuple[User, Organization]:
    token = extract_bearer_token(request)
    settings = request.app.state.settings
    claims = decode_access_token(token, settings.jwt_secret_key)
    db = _get_db(request)
    assert db.session_factory is not None

    async with db.session_factory() as session:
        user = await session.get(User, uuid.UUID(claims.user_id))
        if user is None or not user.is_active:
            raise AuthenticationError("User account is no longer active.")
        org = await session.get(Organization, user.org_id)
        if org is None:
            raise AuthenticationError("Organization not found.")
        return user, org


CurrentUserOrg = Annotated[tuple[User, Organization], Depends(_require_jwt_user)]


@router.get("/me", response_model=MeResponse)
async def get_me(current: CurrentUserOrg) -> MeResponse:
    """Return the signed-in user profile and organization details."""
    user, org = current
    return MeResponse(
        user=UserSummary.model_validate(user),
        org=OrgInfo.model_validate(org),
    )
