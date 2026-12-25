"""SQLAlchemy 2.0 ORM models for multi-tenant auth, policies, and model pricing."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import (
    JSON,
    Boolean,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    Uuid,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship

try:
    from pgvector.sqlalchemy import Vector
except ImportError:  # pragma: no cover
    Vector = None  # type: ignore[assignment,misc]


def _utcnow() -> datetime:
    return datetime.now(UTC)


JSONVariant = JSON().with_variant(JSONB(), "postgresql")
StringArrayVariant = JSON().with_variant(ARRAY(Text()), "postgresql")
EmbeddingVectorVariant = (
    JSON().with_variant(Vector(384), "postgresql") if Vector is not None else JSON()
)


class Base(DeclarativeBase):
    """Base declarative class for all gateway ORM models."""


class Organization(Base):
    __tablename__ = "organizations"

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    name: Mapped[str] = mapped_column(Text, nullable=False, unique=True)
    monthly_budget_usd: Mapped[Decimal | None] = mapped_column(Numeric(12, 4), nullable=True)
    daily_budget_usd: Mapped[Decimal | None] = mapped_column(Numeric(12, 4), nullable=True)
    alert_webhook_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    store_log_previews: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow
    )

    teams: Mapped[list[Team]] = relationship(back_populates="organization", cascade="all, delete")
    api_keys: Mapped[list[ApiKey]] = relationship(
        back_populates="organization", cascade="all, delete"
    )
    users: Mapped[list[User]] = relationship(
        back_populates="organization", cascade="all, delete"
    )
    provider_credentials: Mapped[list[ProviderCredentialRecord]] = relationship(
        back_populates="organization", cascade="all, delete"
    )


class User(Base):
    """SaaS dashboard user account bound to an Organization."""

    __tablename__ = "users"

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    email: Mapped[str] = mapped_column(Text, nullable=False, unique=True, index=True)
    password_hash: Mapped[str] = mapped_column(Text, nullable=False)
    name: Mapped[str] = mapped_column(Text, nullable=False)
    org_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False
    )
    role: Mapped[str] = mapped_column(String(24), nullable=False, default="org_admin")
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow
    )

    organization: Mapped[Organization] = relationship(back_populates="users")


class ProviderCredentialRecord(Base):
    """Per-organization AES-GCM encrypted BYOK upstream provider API credentials."""

    __tablename__ = "provider_credentials"
    __table_args__ = (
        UniqueConstraint("org_id", "provider", name="uq_provider_creds_org_provider"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    org_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False
    )
    provider: Mapped[str] = mapped_column(String(32), nullable=False)
    encrypted_api_key: Mapped[str] = mapped_column(Text, nullable=False)
    key_hint: Mapped[str] = mapped_column(String(16), nullable=False)
    base_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow, onupdate=_utcnow
    )

    organization: Mapped[Organization] = relationship(back_populates="provider_credentials")


class Team(Base):
    __tablename__ = "teams"
    __table_args__ = (UniqueConstraint("org_id", "name", name="uq_teams_org_name"),)

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    org_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False
    )
    name: Mapped[str] = mapped_column(Text, nullable=False)
    monthly_budget_usd: Mapped[Decimal | None] = mapped_column(Numeric(12, 4), nullable=True)
    daily_budget_usd: Mapped[Decimal | None] = mapped_column(Numeric(12, 4), nullable=True)
    default_guardrail_policy_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True), nullable=True
    )
    default_routing_policy_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow
    )

    organization: Mapped[Organization] = relationship(back_populates="teams")


class GuardrailPolicy(Base):
    __tablename__ = "guardrail_policies"

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    org_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False
    )
    name: Mapped[str] = mapped_column(Text, nullable=False)
    secrets_mode: Mapped[str] = mapped_column(String(16), nullable=False, default="REDACT")
    pii_mode: Mapped[str] = mapped_column(String(16), nullable=False, default="REDACT")
    pii_entities: Mapped[list[str]] = mapped_column(
        StringArrayVariant,
        nullable=False,
        default=lambda: ["EMAIL_ADDRESS", "PHONE_NUMBER", "US_SSN", "CREDIT_CARD", "PERSON"],
    )
    rehydrate_pii: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    injection_mode: Mapped[str] = mapped_column(String(16), nullable=False, default="BLOCK")
    injection_threshold: Mapped[float] = mapped_column(Float, nullable=False, default=0.85)
    output_scan_enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    on_ml_error: Mapped[str] = mapped_column(String(16), nullable=False, default="FAIL_OPEN")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow, onupdate=_utcnow
    )


class RoutingPolicy(Base):
    __tablename__ = "routing_policies"

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    org_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False
    )
    name: Mapped[str] = mapped_column(Text, nullable=False)
    strategy: Mapped[str] = mapped_column(String(16), nullable=False, default="direct")
    aliases: Mapped[dict[str, Any]] = mapped_column(JSONVariant, nullable=False, default=dict)
    fallback_chains: Mapped[dict[str, Any]] = mapped_column(
        JSONVariant, nullable=False, default=dict
    )
    max_retries: Mapped[int] = mapped_column(Integer, nullable=False, default=2)
    timeout_ms: Mapped[int] = mapped_column(Integer, nullable=False, default=30000)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow, onupdate=_utcnow
    )


class ApiKey(Base):
    __tablename__ = "api_keys"
    __table_args__ = (Index("idx_api_keys_org_team", "org_id", "team_id"),)

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    org_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False
    )
    team_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("teams.id", ondelete="SET NULL"), nullable=True
    )
    name: Mapped[str] = mapped_column(Text, nullable=False)
    key_prefix: Mapped[str] = mapped_column(String(32), nullable=False)
    key_hash: Mapped[str] = mapped_column(String(64), nullable=False, unique=True, index=True)
    role: Mapped[str] = mapped_column(String(24), nullable=False, default="developer")
    scopes: Mapped[list[str]] = mapped_column(
        StringArrayVariant,
        nullable=False,
        default=lambda: ["chat", "embeddings", "models"],
    )
    allowed_models: Mapped[list[str] | None] = mapped_column(StringArrayVariant, nullable=True)
    rpm_limit: Mapped[int] = mapped_column(Integer, nullable=False, default=60)
    tpm_limit: Mapped[int] = mapped_column(Integer, nullable=False, default=100000)
    daily_budget_usd: Mapped[Decimal | None] = mapped_column(Numeric(12, 4), nullable=True)
    monthly_budget_usd: Mapped[Decimal | None] = mapped_column(Numeric(12, 4), nullable=True)
    guardrail_policy_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("guardrail_policies.id", ondelete="SET NULL"), nullable=True
    )
    routing_policy_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("routing_policies.id", ondelete="SET NULL"), nullable=True
    )
    billing_tag: Mapped[str | None] = mapped_column(Text, nullable=True)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow
    )

    organization: Mapped[Organization] = relationship(back_populates="api_keys")
    team: Mapped[Team | None] = relationship()


class ModelCatalog(Base):
    __tablename__ = "model_catalog"
    __table_args__ = (
        UniqueConstraint("provider", "model_name", "effective_from", name="uq_model_catalog_ver"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    provider: Mapped[str] = mapped_column(String(32), nullable=False)
    model_name: Mapped[str] = mapped_column(Text, nullable=False)
    canonical_name: Mapped[str] = mapped_column(Text, nullable=False)
    input_cost_per_1m_usd: Mapped[Decimal] = mapped_column(Numeric(12, 6), nullable=False)
    output_cost_per_1m_usd: Mapped[Decimal] = mapped_column(Numeric(12, 6), nullable=False)
    context_window: Mapped[int] = mapped_column(Integer, nullable=False)
    supports_tools: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    supports_json_schema: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    supports_streaming: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    is_enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    effective_from: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow
    )


class SemanticCacheEntry(Base):
    __tablename__ = "semantic_cache"
    __table_args__ = (
        Index("idx_semantic_cache_scope", "org_id", "model", "system_prompt_hash", "expires_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    org_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    model: Mapped[str] = mapped_column(Text, nullable=False)
    system_prompt_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    prompt_embedding: Mapped[Any] = mapped_column(EmbeddingVectorVariant, nullable=False)
    prompt_preview: Mapped[str | None] = mapped_column(Text, nullable=True)
    response_payload: Mapped[dict[str, Any]] = mapped_column(JSONVariant, nullable=False)
    provider: Mapped[str] = mapped_column(String(32), nullable=False, default="openai")
    upstream_model: Mapped[str] = mapped_column(Text, nullable=False, default="")
    prompt_tokens: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    completion_tokens: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    hit_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow
    )
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class RequestLog(Base):
    __tablename__ = "request_logs"
    __table_args__ = (
        Index("idx_request_logs_org_time", "org_id", "created_at"),
        Index("idx_request_logs_team_time", "team_id", "created_at"),
        Index("idx_request_logs_model_time", "resolved_provider", "resolved_model", "created_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    request_id: Mapped[str] = mapped_column(Text, nullable=False, index=True)
    org_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    team_id: Mapped[uuid.UUID | None] = mapped_column(Uuid(as_uuid=True), nullable=True)
    api_key_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    billing_tag: Mapped[str | None] = mapped_column(Text, nullable=True)
    endpoint: Mapped[str] = mapped_column(String(64), nullable=False)
    requested_model: Mapped[str] = mapped_column(Text, nullable=False)
    resolved_provider: Mapped[str | None] = mapped_column(String(32), nullable=True)
    resolved_model: Mapped[str | None] = mapped_column(Text, nullable=True)
    is_stream: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    status_code: Mapped[int] = mapped_column(Integer, nullable=False)
    cache_status: Mapped[str] = mapped_column(String(16), nullable=False, default="MISS")
    fallback_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    is_partial: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    guardrail_action: Mapped[str | None] = mapped_column(String(16), nullable=True)
    guardrail_reasons: Mapped[list[str] | None] = mapped_column(JSONVariant, nullable=True)
    prompt_tokens: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    completion_tokens: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    total_tokens: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    cost_usd: Mapped[Decimal] = mapped_column(Numeric(14, 8), nullable=False, default=Decimal("0"))
    saved_cost_usd: Mapped[Decimal] = mapped_column(
        Numeric(14, 8), nullable=False, default=Decimal("0")
    )
    latency_ms: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    ttft_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    redacted_prompt: Mapped[str | None] = mapped_column(Text, nullable=True)
    redacted_response: Mapped[str | None] = mapped_column(Text, nullable=True)
    error_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow
    )
