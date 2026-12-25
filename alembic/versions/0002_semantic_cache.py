"""Add pgvector extension and Tier-2 semantic_cache table with HNSW cosine index.

Revision ID: 0002_semantic_cache
Revises: 0001_core_tenant_schema
Create Date: 2026-12-25
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from pgvector.sqlalchemy import Vector
from sqlalchemy.dialects import postgresql

revision: str = "0002_semantic_cache"
down_revision: str | None = "0001_core_tenant_schema"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name == "postgresql":
        op.execute("CREATE EXTENSION IF NOT EXISTS vector")

    op.create_table(
        "semantic_cache",
        sa.Column("id", sa.Uuid(as_uuid=True), primary_key=True),
        sa.Column("org_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("model", sa.Text(), nullable=False),
        sa.Column("system_prompt_hash", sa.String(64), nullable=False),
        sa.Column(
            "prompt_embedding",
            sa.JSON().with_variant(Vector(384), "postgresql"),
            nullable=False,
        ),
        sa.Column("prompt_preview", sa.Text(), nullable=True),
        sa.Column(
            "response_payload",
            sa.JSON().with_variant(postgresql.JSONB(), "postgresql"),
            nullable=False,
        ),
        sa.Column("provider", sa.String(32), nullable=False, server_default="openai"),
        sa.Column("upstream_model", sa.Text(), nullable=False, server_default=""),
        sa.Column("prompt_tokens", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("completion_tokens", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("hit_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
    )

    op.create_index(
        "idx_semantic_cache_scope",
        "semantic_cache",
        ["org_id", "model", "system_prompt_hash", "expires_at"],
    )

    if bind.dialect.name == "postgresql":
        op.execute(
            "CREATE INDEX idx_semantic_cache_hnsw "
            "ON semantic_cache USING hnsw (prompt_embedding vector_cosine_ops) "
            "WITH (m = 16, ef_construction = 64)"
        )


def downgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name == "postgresql":
        op.execute("DROP INDEX IF EXISTS idx_semantic_cache_hnsw")
    op.drop_index("idx_semantic_cache_scope", table_name="semantic_cache")
    op.drop_table("semantic_cache")
