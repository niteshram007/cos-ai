# ruff: noqa: E501
"""awareness core phase C: reflection (episodes and the mind's diary)

Revision ID: 0019
Revises: 0018
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0019"
down_revision: str | None = "0018"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _principal() -> sa.Column:
    return sa.Column(
        "principal_id",
        postgresql.UUID(as_uuid=True),
        sa.ForeignKey("principals.id", ondelete="CASCADE"),
        nullable=False,
    )


def upgrade() -> None:
    op.create_table(
        "episodes",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        _principal(),
        sa.Column("day", sa.Date, nullable=False),
        sa.Column("kind", sa.String(16), nullable=False),
        sa.Column("source", sa.String(80), nullable=False),
        sa.Column("title", sa.String(200), nullable=False),
        sa.Column("summary", sa.Text, nullable=False),
        sa.Column("refs", postgresql.JSONB, nullable=False, server_default="[]"),
        sa.Column("people", postgresql.JSONB, nullable=False, server_default="[]"),
        sa.Column("occurred_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("model", sa.String(64)),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.UniqueConstraint("principal_id", "source", name="uq_episodes_source"),
    )
    op.create_index("ix_episodes_principal_occurred", "episodes", ["principal_id", "occurred_at"])
    op.create_index("ix_episodes_refs", "episodes", ["refs"], postgresql_using="gin")
    op.create_table(
        "reflections",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        _principal(),
        sa.Column("day", sa.Date, nullable=False),
        sa.Column("summary", sa.Text, nullable=False),
        sa.Column("lessons", postgresql.JSONB, nullable=False, server_default="[]"),
        sa.Column("tuning", postgresql.JSONB, nullable=False, server_default="{}"),
        sa.Column("stats", postgresql.JSONB, nullable=False, server_default="{}"),
        sa.Column("complete", sa.Boolean, nullable=False, server_default=sa.false()),
        sa.Column("model", sa.String(64)),
        sa.Column("cost_usd", sa.Float, nullable=False, server_default="0"),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.UniqueConstraint("principal_id", "day", name="uq_reflections_day"),
    )


def downgrade() -> None:
    op.drop_table("reflections")
    op.drop_index("ix_episodes_refs", table_name="episodes")
    op.drop_index("ix_episodes_principal_occurred", table_name="episodes")
    op.drop_table("episodes")
