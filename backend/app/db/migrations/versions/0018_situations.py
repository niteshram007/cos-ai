# ruff: noqa: E501
"""awareness core: situations and rule-based thoughts (entity refs on events)

Revision ID: 0018
Revises: 0017
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0018"
down_revision: str | None = "0017"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "awareness_events",
        sa.Column("refs", postgresql.JSONB, nullable=False, server_default="[]"),
    )
    op.create_table(
        "situations",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "principal_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("principals.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("title", sa.String(200), nullable=False),
        sa.Column("refs", postgresql.JSONB, nullable=False, server_default="[]"),
        sa.Column("event_ids", postgresql.JSONB, nullable=False, server_default="[]"),
        sa.Column("kinds", postgresql.JSONB, nullable=False, server_default="[]"),
        sa.Column("salience", sa.Integer, nullable=False, server_default="0"),
        sa.Column("status", sa.String(16), nullable=False, server_default="open"),
        sa.Column(
            "opened_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column("closed_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index("ix_situations_principal_status", "situations", ["principal_id", "status"])
    op.add_column(
        "thoughts", sa.Column("source", sa.String(8), nullable=False, server_default="model")
    )
    op.add_column("thoughts", sa.Column("rule", sa.String(48), nullable=True))
    op.add_column("thoughts", sa.Column("rule_key", sa.String(200), nullable=True))
    op.add_column("thoughts", sa.Column("confidence", sa.Float, nullable=True))
    op.add_column(
        "thoughts",
        sa.Column(
            "situation_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("situations.id", ondelete="SET NULL"),
            nullable=True,
        ),
    )


def downgrade() -> None:
    op.drop_column("thoughts", "situation_id")
    op.drop_column("thoughts", "confidence")
    op.drop_column("thoughts", "rule_key")
    op.drop_column("thoughts", "rule")
    op.drop_column("thoughts", "source")
    op.drop_index("ix_situations_principal_status", table_name="situations")
    op.drop_table("situations")
    op.drop_column("awareness_events", "refs")
