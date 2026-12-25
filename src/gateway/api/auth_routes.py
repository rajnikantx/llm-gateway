"""Self-serve SaaS authentication routes: Email/Password, Google OAuth, and Current User."""

from __future__ import annotations

import secrets
import uuid
from datetime import datetime
from decimal import Decimal
from typing import Annotated

from fastapi import APIRouter, Depends, Request, status
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from gateway.api.errors import AuthenticationError, BadRequestError, GatewayError
from gateway.auth.crypto import generate_virtual_key, hash_virtual_key
from gateway.auth.google_oauth import GoogleTokenVerifier
from gateway.auth.jwt_auth import (
    create_access_token,
    decode_access_token,
    hash_password,
    verify_password,
)
from gateway.auth.middleware import extract_bearer_token
from gateway.config import Settings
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


class GoogleAuthRequest(BaseModel):
    credential: str = Field(min_length=20, max_length=4096)


class AuthConfigResponse(BaseModel):
    google_oauth_enabled: bool
    google_client_id: str | None = None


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


def _get_google_verifier(request: Request) -> GoogleTokenVerifier:
    verifier: GoogleTokenVerifier | None = getattr(request.app.state, "google_verifier", None)
    if verifier is None:
        verifier = GoogleTokenVerifier()
        request.app.state.google_verifier = verifier
    return verifier


def _normalize_email(email: str) -> str:
    cleaned = email.strip().lower()
    if "@" not in cleaned or "." not in cleaned.split("@", 1)[-1]:
        raise BadRequestError("Please enter a valid email address.", code="invalid_email")
    return cleaned


async def _provision_new_user_workspace(
    session: AsyncSession,
    *,
    email: str,
    display_name: str,
    password_hash: str,
    settings: Settings,
    desired_org_name: str | None = None,
) -> tuple[User, Organization, str]:
    """Create an isolated Organization, User, default policies, and starter virtual key."""
    base_org_name = (desired_org_name or "").strip() or f"{display_name}'s Workspace"
    org_name = base_org_name
    existing_org = (
        await session.execute(select(Organization).where(Organization.name == org_name))
    ).scalar_one_or_none()
    if existing_org is not None:
        org_name = f"{base_org_name} ({secrets.token_hex(2)})"

    org = Organization(
        name=org_name,
        monthly_budget_usd=Decimal("100.0000"),
        daily_budget_usd=Decimal("25.0000"),
    )
    session.add(org)
    await session.flush()

    user = User(
        email=email,
        password_hash=password_hash,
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
    return user, org, raw_live_key


@router.get("/config", response_model=AuthConfigResponse)
async def get_auth_config(request: Request) -> AuthConfigResponse:
    """Return public authentication capabilities (such as Google OAuth Client ID)."""
    settings: Settings = request.app.state.settings
    client_id = (settings.google_client_id or "").strip() or None
    return AuthConfigResponse(
        google_oauth_enabled=client_id is not None,
        google_client_id=client_id,
    )


@router.post("/signup", response_model=AuthResponse, status_code=status.HTTP_201_CREATED)
async def signup(payload: SignupRequest, request: Request) -> AuthResponse:
    """Register a new SaaS account, auto-provision an Organization, policies, and starter key."""
    db = _get_db(request)
    assert db.session_factory is not None
    settings: Settings = request.app.state.settings

    email = _normalize_email(payload.email)
    display_name = payload.name.strip()

    async with db.session_factory() as session:
        existing_user = (
            await session.execute(select(User).where(User.email == email))
        ).scalar_one_or_none()
        if existing_user is not None:
            raise BadRequestError(
                "An account with this email is already registered.",
                code="email_already_registered",
            )

        user, org, raw_live_key = await _provision_new_user_workspace(
            session,
            email=email,
            display_name=display_name,
            password_hash=hash_password(payload.password),
            settings=settings,
            desired_org_name=payload.org_name,
        )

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
    settings: Settings = request.app.state.settings

    email = payload.email.strip().lower()
    async with db.session_factory() as session:
        user = (
            await session.execute(select(User).where(User.email == email))
        ).scalar_one_or_none()
        if (
            user is None
            or not user.is_active
            or not verify_password(payload.password, user.password_hash)
        ):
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


@router.post("/google", response_model=AuthResponse)
async def google_login(payload: GoogleAuthRequest, request: Request) -> AuthResponse:
    """Verify a Google Identity Services ID token and sign in or auto-provision the user."""
    settings: Settings = request.app.state.settings
    client_id = (settings.google_client_id or "").strip()
    if not client_id:
        raise BadRequestError(
            "Google OAuth login is not enabled on this server.",
            code="google_oauth_not_configured",
        )

    verifier = _get_google_verifier(request)
    identity = await verifier.verify_id_token(
        payload.credential,
        expected_client_id=client_id,
    )

    db = _get_db(request)
    assert db.session_factory is not None

    starter_api_key: str | None = None
    async with db.session_factory() as session:
        user = (
            await session.execute(select(User).where(User.email == identity.email))
        ).scalar_one_or_none()
        if user is not None:
            if not user.is_active:
                raise AuthenticationError("User account is disabled.")
            org = await session.get(Organization, user.org_id)
            if org is None:
                raise AuthenticationError("User organization not found.")
        else:
            user, org, starter_api_key = await _provision_new_user_workspace(
                session,
                email=identity.email,
                display_name=identity.name,
                password_hash=hash_password(secrets.token_urlsafe(32)),
                settings=settings,
            )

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
        starter_api_key=starter_api_key,
    )


async def _require_jwt_user(request: Request) -> tuple[User, Organization]:
    token = extract_bearer_token(request)
    settings: Settings = request.app.state.settings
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
