"""Create core multi-tenant schema (orgs, teams, policies, api_keys, model_catalog).

Revision ID: 0001_core_tenant_schema
Revises:
Create Date: 2026-12-25
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0001_core_tenant_schema"
down_revision: str | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "organizations",
        sa.Column("id", sa.Uuid(as_uuid=True), primary_key=True),
        sa.Column("name", sa.Text(), nullable=False, unique=True),
        sa.Column("monthly_budget_usd", sa.Numeric(12, 4), nullable=True),
        sa.Column("daily_budget_usd", sa.Numeric(12, 4), nullable=True),
        sa.Column("alert_webhook_url", sa.Text(), nullable=True),
        sa.Column("store_log_previews", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
    )

    op.create_table(
        "teams",
        sa.Column("id", sa.Uuid(as_uuid=True), primary_key=True),
        sa.Column(
            "org_id",
            sa.Uuid(as_uuid=True),
            sa.ForeignKey("organizations.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("monthly_budget_usd", sa.Numeric(12, 4), nullable=True),
        sa.Column("daily_budget_usd", sa.Numeric(12, 4), nullable=True),
        sa.Column("default_guardrail_policy_id", sa.Uuid(as_uuid=True), nullable=True),
        sa.Column("default_routing_policy_id", sa.Uuid(as_uuid=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.UniqueConstraint("org_id", "name", name="uq_teams_org_name"),
    )

    op.create_table(
        "guardrail_policies",
        sa.Column("id", sa.Uuid(as_uuid=True), primary_key=True),
        sa.Column(
            "org_id",
            sa.Uuid(as_uuid=True),
            sa.ForeignKey("organizations.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("secrets_mode", sa.String(16), nullable=False, server_default="REDACT"),
        sa.Column("pii_mode", sa.String(16), nullable=False, server_default="REDACT"),
        sa.Column(
            "pii_entities",
            sa.JSON().with_variant(postgresql.ARRAY(sa.Text()), "postgresql"),
            nullable=False,
        ),
        sa.Column("rehydrate_pii", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("injection_mode", sa.String(16), nullable=False, server_default="BLOCK"),
        sa.Column("injection_threshold", sa.Float(), nullable=False, server_default="0.85"),
        sa.Column("output_scan_enabled", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("on_ml_error", sa.String(16), nullable=False, server_default="FAIL_OPEN"),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
    )

    op.create_table(
        "routing_policies",
        sa.Column("id", sa.Uuid(as_uuid=True), primary_key=True),
        sa.Column(
            "org_id",
            sa.Uuid(as_uuid=True),
            sa.ForeignKey("organizations.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("strategy", sa.String(16), nullable=False, server_default="direct"),
        sa.Column(
            "aliases",
            sa.JSON().with_variant(postgresql.JSONB(), "postgresql"),
            nullable=False,
            server_default="{}",
        ),
        sa.Column(
            "fallback_chains",
            sa.JSON().with_variant(postgresql.JSONB(), "postgresql"),
            nullable=False,
            server_default="{}",
        ),
        sa.Column("max_retries", sa.Integer(), nullable=False, server_default="2"),
        sa.Column("timeout_ms", sa.Integer(), nullable=False, server_default="30000"),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
    )

    op.create_table(
        "api_keys",
        sa.Column("id", sa.Uuid(as_uuid=True), primary_key=True),
        sa.Column(
            "org_id",
            sa.Uuid(as_uuid=True),
            sa.ForeignKey("organizations.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "team_id",
            sa.Uuid(as_uuid=True),
            sa.ForeignKey("teams.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("key_prefix", sa.String(32), nullable=False),
        sa.Column("key_hash", sa.String(64), nullable=False, unique=True),
        sa.Column("role", sa.String(24), nullable=False, server_default="developer"),
        sa.Column(
            "scopes",
            sa.JSON().with_variant(postgresql.ARRAY(sa.Text()), "postgresql"),
            nullable=False,
        ),
        sa.Column(
            "allowed_models",
            sa.JSON().with_variant(postgresql.ARRAY(sa.Text()), "postgresql"),
            nullable=True,
        ),
        sa.Column("rpm_limit", sa.Integer(), nullable=False, server_default="60"),
        sa.Column("tpm_limit", sa.Integer(), nullable=False, server_default="100000"),
        sa.Column("daily_budget_usd", sa.Numeric(12, 4), nullable=True),
        sa.Column("monthly_budget_usd", sa.Numeric(12, 4), nullable=True),
        sa.Column(
            "guardrail_policy_id",
            sa.Uuid(as_uuid=True),
            sa.ForeignKey("guardrail_policies.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column(
            "routing_policy_id",
            sa.Uuid(as_uuid=True),
            sa.ForeignKey("routing_policies.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("billing_tag", sa.Text(), nullable=True),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
    )
    op.create_index("idx_api_keys_org_team", "api_keys", ["org_id", "team_id"])
    op.create_index("ix_api_keys_key_hash", "api_keys", ["key_hash"], unique=True)

    op.create_table(
        "model_catalog",
        sa.Column("id", sa.Uuid(as_uuid=True), primary_key=True),
        sa.Column("provider", sa.String(32), nullable=False),
        sa.Column("model_name", sa.Text(), nullable=False),
        sa.Column("canonical_name", sa.Text(), nullable=False),
        sa.Column("input_cost_per_1m_usd", sa.Numeric(12, 6), nullable=False),
        sa.Column("output_cost_per_1m_usd", sa.Numeric(12, 6), nullable=False),
        sa.Column("context_window", sa.Integer(), nullable=False),
        sa.Column("supports_tools", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("supports_json_schema", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("supports_streaming", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("is_enabled", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column(
            "effective_from",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.UniqueConstraint("provider", "model_name", "effective_from", name="uq_model_catalog_ver"),
    )


def downgrade() -> None:
    op.drop_table("model_catalog")
    op.drop_index("ix_api_keys_key_hash", table_name="api_keys")
    op.drop_index("idx_api_keys_org_team", table_name="api_keys")
    op.drop_table("api_keys")
    op.drop_table("routing_policies")
    op.drop_table("guardrail_policies")
    op.drop_table("teams")
    op.drop_table("organizations")
