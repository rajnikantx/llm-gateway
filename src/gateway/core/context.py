"""Immutable per-request TenantContext attached by Layer 2 authentication."""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

RoleType = Literal["super_admin", "org_admin", "team_admin", "developer", "readonly"]

ADMIN_ROLES: frozenset[str] = frozenset({"super_admin", "org_admin", "team_admin"})


class TenantContext(BaseModel):
    """Immutable tenant, RBAC, quota, and policy metadata bound to an authenticated request."""

    model_config = ConfigDict(frozen=True)

    key_id: str
    org_id: str
    team_id: str | None = None
    key_name: str
    key_prefix: str
    role: RoleType = "developer"
    scopes: tuple[str, ...] = ("chat", "embeddings", "models")
    allowed_models: tuple[str, ...] | None = None
    rpm_limit: int = 60
    tpm_limit: int = 100000
    daily_budget_usd: Decimal | None = None
    monthly_budget_usd: Decimal | None = None
    org_daily_budget_usd: Decimal | None = None
    org_monthly_budget_usd: Decimal | None = None
    team_daily_budget_usd: Decimal | None = None
    team_monthly_budget_usd: Decimal | None = None
    guardrail_policy_id: str | None = None
    routing_policy_id: str | None = None
    billing_tag: str | None = None
    expires_at: datetime | None = Field(default=None)

    def has_scope(self, scope: str) -> bool:
        return "admin" in self.scopes or "*" in self.scopes or scope in self.scopes

    def is_expired(self, now: datetime | None = None) -> bool:
        if self.expires_at is None:
            return False
        ref = now or datetime.now(UTC)
        exp = self.expires_at
        if exp.tzinfo is None:
            exp = exp.replace(tzinfo=UTC)
        return ref >= exp

    def is_model_allowed(
        self,
        requested_model: str,
        *,
        provider: str | None = None,
        upstream_model: str | None = None,
    ) -> bool:
        if self.allowed_models is None:
            return True
        allowed = set(self.allowed_models)
        if "*" in allowed or requested_model in allowed:
            return True
        if upstream_model and upstream_model in allowed:
            return True
        return bool(provider and upstream_model and f"{provider}/{upstream_model}" in allowed)

    def can_access_org(self, target_org_id: str) -> bool:
        return self.role == "super_admin" or self.org_id == target_org_id

    def can_access_team(self, target_org_id: str, target_team_id: str | None) -> bool:
        if self.role == "super_admin":
            return True
        if self.org_id != target_org_id:
            return False
        if self.role == "org_admin":
            return True
        return self.team_id is not None and self.team_id == target_team_id
