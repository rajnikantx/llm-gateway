"""Create range-partitioned request_logs table for async audit & cost analytics.

Revision ID: 0003_request_logs_partitioned
Revises: 0002_semantic_cache
Create Date: 2026-12-25
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0003_request_logs_partitioned"
down_revision: str | None = "0002_semantic_cache"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name == "postgresql":
        op.execute(
            """
            CREATE TABLE request_logs (
                id                UUID NOT NULL,
                request_id        TEXT NOT NULL,
                org_id            UUID NOT NULL,
                team_id           UUID,
                api_key_id        UUID NOT NULL,
                billing_tag       TEXT,
                endpoint          VARCHAR(64) NOT NULL,
                requested_model   TEXT NOT NULL,
                resolved_provider VARCHAR(32),
                resolved_model    TEXT,
                is_stream         BOOLEAN NOT NULL DEFAULT FALSE,
                status_code       INTEGER NOT NULL,
                cache_status      VARCHAR(16) NOT NULL DEFAULT 'MISS',
                fallback_count    INTEGER NOT NULL DEFAULT 0,
                is_partial        BOOLEAN NOT NULL DEFAULT FALSE,
                guardrail_action  VARCHAR(16),
                guardrail_reasons JSONB,
                prompt_tokens     INTEGER NOT NULL DEFAULT 0,
                completion_tokens INTEGER NOT NULL DEFAULT 0,
                total_tokens      INTEGER NOT NULL DEFAULT 0,
                cost_usd          NUMERIC(14, 8) NOT NULL DEFAULT 0,
                saved_cost_usd    NUMERIC(14, 8) NOT NULL DEFAULT 0,
                latency_ms        INTEGER NOT NULL DEFAULT 0,
                ttft_ms           INTEGER,
                redacted_prompt   TEXT,
                redacted_response TEXT,
                error_code        VARCHAR(64),
                created_at        TIMESTAMPTZ NOT NULL DEFAULT now(),
                PRIMARY KEY (id, created_at)
            ) PARTITION BY RANGE (created_at);
            """
        )
        op.execute(
            "CREATE TABLE request_logs_default PARTITION OF request_logs DEFAULT;"
        )
        op.execute(
            "CREATE INDEX idx_request_logs_org_time ON request_logs (org_id, created_at DESC);"
        )
        op.execute(
            "CREATE INDEX idx_request_logs_team_time ON request_logs (team_id, created_at DESC);"
        )
        op.execute(
            "CREATE INDEX idx_request_logs_model_time ON request_logs (resolved_provider, resolved_model, created_at DESC);"
        )
    else:
        op.create_table(
            "request_logs",
            sa.Column("id", sa.Uuid(as_uuid=True), primary_key=True),
            sa.Column("request_id", sa.Text(), nullable=False),
            sa.Column("org_id", sa.Uuid(as_uuid=True), nullable=False),
            sa.Column("team_id", sa.Uuid(as_uuid=True), nullable=True),
            sa.Column("api_key_id", sa.Uuid(as_uuid=True), nullable=False),
            sa.Column("billing_tag", sa.Text(), nullable=True),
            sa.Column("endpoint", sa.String(64), nullable=False),
            sa.Column("requested_model", sa.Text(), nullable=False),
            sa.Column("resolved_provider", sa.String(32), nullable=True),
            sa.Column("resolved_model", sa.Text(), nullable=True),
            sa.Column("is_stream", sa.Boolean(), nullable=False, server_default=sa.false()),
            sa.Column("status_code", sa.Integer(), nullable=False),
            sa.Column("cache_status", sa.String(16), nullable=False, server_default="MISS"),
            sa.Column("fallback_count", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("is_partial", sa.Boolean(), nullable=False, server_default=sa.false()),
            sa.Column("guardrail_action", sa.String(16), nullable=True),
            sa.Column(
                "guardrail_reasons",
                sa.JSON().with_variant(postgresql.JSONB(), "postgresql"),
                nullable=True,
            ),
            sa.Column("prompt_tokens", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("completion_tokens", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("total_tokens", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("cost_usd", sa.Numeric(14, 8), nullable=False, server_default="0"),
            sa.Column("saved_cost_usd", sa.Numeric(14, 8), nullable=False, server_default="0"),
            sa.Column("latency_ms", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("ttft_ms", sa.Integer(), nullable=True),
            sa.Column("redacted_prompt", sa.Text(), nullable=True),
            sa.Column("redacted_response", sa.Text(), nullable=True),
            sa.Column("error_code", sa.String(64), nullable=True),
            sa.Column(
                "created_at",
                sa.DateTime(timezone=True),
                nullable=False,
                server_default=sa.func.now(),
            ),
        )
        op.create_index("idx_request_logs_org_time", "request_logs", ["org_id", "created_at"])


def downgrade() -> None:
    op.drop_table("request_logs")
