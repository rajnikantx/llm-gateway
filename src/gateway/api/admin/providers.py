"""Control Plane endpoints for per-organization encrypted BYOK provider API keys."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Literal

from fastapi import APIRouter, Request
from pydantic import BaseModel, Field
from sqlalchemy import select

from gateway.api.errors import BadRequestError, GatewayError
from gateway.auth.middleware import OrgAdminTenant
from gateway.db.models import ProviderCredentialRecord
from gateway.db.session import DatabaseManager
from gateway.providers.credentials import (
    SUPPORTED_PROVIDERS,
    ByokCredentialResolver,
    encrypt_secret,
    make_key_hint,
)

router = APIRouter(prefix="/admin/v1/provider-keys", tags=["admin-provider-keys"])


class ProviderKeyUpsertRequest(BaseModel):
    api_key: str = Field(min_length=2, max_length=512)
    base_url: str | None = Field(default=None, max_length=512)


class ProviderKeyStatusResponse(BaseModel):
    provider: str
    configured: bool
    source: Literal["byok", "platform", "none"]
    key_hint: str | None = None
    base_url: str | None = None
    default_base_url: str
    updated_at: datetime | None = None


def _get_db(request: Request) -> DatabaseManager:
    db: DatabaseManager = request.app.state.db
    if db.session_factory is None:
        raise GatewayError("Database session factory not initialized.", status_code=503)
    return db


def _validate_provider(provider: str) -> str:
    cleaned = provider.strip().lower()
    if cleaned not in SUPPORTED_PROVIDERS:
        raise BadRequestError(
            f"Unsupported provider '{provider}'. Supported: {', '.join(SUPPORTED_PROVIDERS)}.",
            code="unsupported_provider",
        )
    return cleaned


@router.get("", response_model=list[ProviderKeyStatusResponse])
async def list_provider_keys(
    request: Request,
    tenant: OrgAdminTenant,
) -> list[ProviderKeyStatusResponse]:
    """List BYOK / platform fallback configuration status for every supported provider."""
    resolver: ByokCredentialResolver = request.app.state.credential_resolver
    statuses = await resolver.list_status(tenant.org_id)
    return [
        ProviderKeyStatusResponse(
            provider=s.provider,
            configured=s.configured,
            source=s.source,
            key_hint=s.key_hint,
            base_url=s.base_url,
            default_base_url=s.default_base_url,
            updated_at=s.updated_at,
        )
        for s in statuses
    ]


@router.put("/{provider}", response_model=ProviderKeyStatusResponse)
async def upsert_provider_key(
    provider: str,
    payload: ProviderKeyUpsertRequest,
    request: Request,
    tenant: OrgAdminTenant,
) -> ProviderKeyStatusResponse:
    """Save or update an AES-GCM encrypted BYOK provider API key for the signed-in org."""
    prov = _validate_provider(provider)
    db = _get_db(request)
    assert db.session_factory is not None
    settings = request.app.state.settings
    resolver: ByokCredentialResolver = request.app.state.credential_resolver

    raw_key = payload.api_key.strip()
    if not raw_key:
        raise BadRequestError("Provider API key cannot be empty.", code="invalid_api_key")

    clean_base_url = payload.base_url.strip().rstrip("/") if payload.base_url else None
    if clean_base_url and not (
        clean_base_url.startswith("http://") or clean_base_url.startswith("https://")
    ):
        raise BadRequestError(
            "Custom base_url must start with http:// or https://.",
            code="invalid_base_url",
        )

    org_uuid = uuid.UUID(tenant.org_id)
    encrypted = encrypt_secret(
        raw_key,
        settings.vault_encryption_key,
        aad=f"{tenant.org_id}:{prov}",
    )
    hint = make_key_hint(raw_key)
    now = datetime.now(UTC)

    async with db.session_factory() as session:
        stmt = select(ProviderCredentialRecord).where(
            ProviderCredentialRecord.org_id == org_uuid,
            ProviderCredentialRecord.provider == prov,
        )
        existing = (await session.execute(stmt)).scalar_one_or_none()
        if existing is None:
            record = ProviderCredentialRecord(
                org_id=org_uuid,
                provider=prov,
                encrypted_api_key=encrypted,
                key_hint=hint,
                base_url=clean_base_url,
                is_active=True,
                updated_at=now,
            )
            session.add(record)
        else:
            existing.encrypted_api_key = encrypted
            existing.key_hint = hint
            existing.base_url = clean_base_url
            existing.is_active = True
            existing.updated_at = now
        await session.commit()

    resolver.invalidate(tenant.org_id)
    return ProviderKeyStatusResponse(
        provider=prov,
        configured=True,
        source="byok",
        key_hint=hint,
        base_url=clean_base_url,
        default_base_url=resolver.default_base_url(prov),
        updated_at=now,
    )


@router.delete("/{provider}", response_model=ProviderKeyStatusResponse)
async def delete_provider_key(
    provider: str,
    request: Request,
    tenant: OrgAdminTenant,
) -> ProviderKeyStatusResponse:
    """Remove an org's BYOK key for a provider (falling back to platform env if configured)."""
    prov = _validate_provider(provider)
    db = _get_db(request)
    assert db.session_factory is not None
    resolver: ByokCredentialResolver = request.app.state.credential_resolver
    org_uuid = uuid.UUID(tenant.org_id)

    async with db.session_factory() as session:
        stmt = select(ProviderCredentialRecord).where(
            ProviderCredentialRecord.org_id == org_uuid,
            ProviderCredentialRecord.provider == prov,
        )
        existing = (await session.execute(stmt)).scalar_one_or_none()
        if existing is not None:
            await session.delete(existing)
            await session.commit()

    resolver.invalidate(tenant.org_id)
    statuses = await resolver.list_status(tenant.org_id)
    matched = next(s for s in statuses if s.provider == prov)
    return ProviderKeyStatusResponse(
        provider=matched.provider,
        configured=matched.configured,
        source=matched.source,
        key_hint=matched.key_hint,
        base_url=matched.base_url,
        default_base_url=matched.default_base_url,
        updated_at=matched.updated_at,
    )
