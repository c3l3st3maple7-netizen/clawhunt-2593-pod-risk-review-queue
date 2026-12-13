"""initial schema: podcast_episode + content_risk_flags

Revision ID: 0001_initial
Revises:
Create Date: 2026-12-13
"""
from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0001_initial"
down_revision: str | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "podcast_episode",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("org_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("site_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("slug", sa.String(length=120), nullable=False),
        sa.Column("status", sa.String(length=20), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("created_by", sa.String(length=64), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_podcast_episode_org_slug", "podcast_episode", ["org_id", "slug"], unique=False)

    op.create_table(
        "content_risk_flags",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("org_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("site_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("episode_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("source", sa.String(length=10), nullable=False),
        sa.Column("risk_type", sa.String(length=40), nullable=False),
        sa.Column("start_sec", sa.Integer(), nullable=False),
        sa.Column("end_sec", sa.Integer(), nullable=False),
        sa.Column("transcript_excerpt", sa.String(length=500), nullable=False),
        sa.Column("ai_confidence", sa.Float(), nullable=True),
        sa.Column("status", sa.String(length=20), nullable=False),
        sa.Column("resolution_note", sa.String(length=500), nullable=True),
        sa.Column("authorization_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("resolved_by", sa.String(length=64), nullable=True),
        sa.Column("resolved_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("created_by", sa.String(length=64), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(["episode_id"], ["podcast_episode.id"]),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "uq_content_risk_flags_idempotency",
        "content_risk_flags",
        ["episode_id", "source", "start_sec", "risk_type"],
        unique=True,
        postgresql_where=sa.text("deleted_at IS NULL"),
    )
    op.create_index(
        "ix_content_risk_flags_episode_status",
        "content_risk_flags",
        ["episode_id", "status"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index("ix_content_risk_flags_episode_status", table_name="content_risk_flags")
    op.drop_index(
        "uq_content_risk_flags_idempotency",
        table_name="content_risk_flags",
        postgresql_where=sa.text("deleted_at IS NULL"),
    )
    op.drop_table("content_risk_flags")
    op.drop_index("ix_podcast_episode_org_slug", table_name="podcast_episode")
    op.drop_table("podcast_episode")
