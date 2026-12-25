"""FastAPI authentication, RBAC, scope, and model allowlist dependencies."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Annotated

import structlog
from fastapi import Depends, Request

from gateway.api.errors import AuthenticationError, AuthorizationError
from gateway.auth.jwt_auth import decode_access_token
from gateway.auth.key_store import ApiKeyStore
from gateway.core.context import ADMIN_ROLES, RoleType, TenantContext

_DEV_BYPASS_TENANT = TenantContext(
    key_id="00000000-0000-0000-0000-000000000000",
    org_id="00000000-0000-0000-0000-000000000000",
    key_name="auth-disabled-dev",
    key_prefix="lgw_live_dev",
    role="super_admin",
    scopes=("*",),
    allowed_models=None,
)


def extract_bearer_token(request: Request) -> str:
    """Extract raw Bearer token from Authorization header."""
    header = request.headers.get("Authorization")
    if not header:
        raise AuthenticationError("Missing Authorization header.")
    parts = header.strip().split(" ", 1)
    if len(parts) != 2 or parts[0].lower() != "bearer" or not parts[1].strip():
        raise AuthenticationError("Authorization header must use Bearer token format.")
    return parts[1].strip()


async def authenticate_request(request: Request) -> TenantContext:
    """Validate Bearer virtual API key or SaaS Dashboard JWT and bind tenant context."""
    settings = request.app.state.settings
    if not settings.auth_enabled:
        request.state.tenant = _DEV_BYPASS_TENANT
        return _DEV_BYPASS_TENANT

    raw_token = extract_bearer_token(request)
    if raw_token.startswith(("lgw_live_", "lgw_admin_")):
        key_store: ApiKeyStore = request.app.state.key_store
        tenant = await key_store.lookup(raw_token)
        if tenant is None:
            raise AuthenticationError("Invalid, revoked, or expired virtual API key.")
    elif raw_token.count(".") == 2:
        claims = decode_access_token(raw_token, settings.jwt_secret_key)
        valid_role: RoleType = (
            claims.role  # type: ignore[assignment]
            if claims.role in ("super_admin", "org_admin", "team_admin", "developer", "readonly")
            else "org_admin"
        )
        tenant = TenantContext(
            key_id=claims.user_id,
            org_id=claims.org_id,
            key_name=claims.email,
            key_prefix="jwt",
            role=valid_role,
            scopes=("admin", "chat", "embeddings", "models"),
            allowed_models=None,
        )
    else:
        raise AuthenticationError("Invalid, revoked, or expired virtual API key.")

    request.state.tenant = tenant
    structlog.contextvars.bind_contextvars(
        org_id=tenant.org_id,
        team_id=tenant.team_id,
        key_id=tenant.key_id,
    )
    return tenant


def require_data_plane_scope(scope: str) -> Callable[[Request], Awaitable[TenantContext]]:
    """Dependency enforcing valid virtual API key + endpoint scope on /v1/* routes."""

    async def _dependency(request: Request) -> TenantContext:
        tenant = await authenticate_request(request)
        if not tenant.has_scope(scope):
            raise AuthorizationError(
                f"API key lacks required scope '{scope}'.",
                code="insufficient_scope",
            )
        return tenant

    return _dependency


def require_admin_roles(
    allowed_roles: tuple[str, ...] = tuple(ADMIN_ROLES),
) -> Callable[[Request], Awaitable[TenantContext]]:
    """Dependency enforcing valid admin virtual key + RBAC role on /admin/v1/* routes."""

    async def _dependency(request: Request) -> TenantContext:
        tenant = await authenticate_request(request)
        if tenant.role not in allowed_roles:
            raise AuthorizationError(
                f"Role '{tenant.role}' is not authorized for this administrative endpoint.",
                code="insufficient_role",
            )
        return tenant

    return _dependency


def enforce_model_allowlist(
    tenant: TenantContext,
    *,
    requested_model: str,
    provider: str,
    upstream_model: str,
) -> None:
    """Raise 403 if the requested/resolved model is not permitted for this virtual key."""
    if not tenant.is_model_allowed(
        requested_model,
        provider=provider,
        upstream_model=upstream_model,
    ):
        raise AuthorizationError(
            f"Model '{requested_model}' is not permitted for this API key.",
            code="model_not_allowed",
        )


# Idiomatic FastAPI Annotated dependencies (zero B008 warnings)
ChatTenant = Annotated[TenantContext, Depends(require_data_plane_scope("chat"))]
EmbeddingsTenant = Annotated[TenantContext, Depends(require_data_plane_scope("embeddings"))]
ModelsTenant = Annotated[TenantContext, Depends(require_data_plane_scope("models"))]
SuperAdminTenant = Annotated[TenantContext, Depends(require_admin_roles(("super_admin",)))]
OrgAdminTenant = Annotated[
    TenantContext, Depends(require_admin_roles(("super_admin", "org_admin")))
]
AnyAdminTenant = Annotated[
    TenantContext, Depends(require_admin_roles(("super_admin", "org_admin", "team_admin")))
]
