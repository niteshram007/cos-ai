# ruff: noqa: E501
"""awareness core: noticed events and background thoughts

Revision ID: 0016
Revises: 0015
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0016"
down_revision: str | None = "0015"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "awareness_events",
        sa.Column("id", sa.BigInteger, primary_key=True, autoincrement=True),
        sa.Column(
            "principal_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("principals.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("kind", sa.String(48), nullable=False),
        sa.Column("subject", sa.Text, nullable=False),
        sa.Column("data", postgresql.JSONB, nullable=False, server_default="{}"),
        sa.Column("salience", sa.Integer, nullable=False, server_default="0"),
        sa.Column("reasons", postgresql.JSONB, nullable=False, server_default="[]"),
        sa.Column("dedupe_key", sa.String(200), nullable=False),
        sa.Column(
            "occurred_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column("appraised_at", sa.DateTime(timezone=True), nullable=True),
        sa.UniqueConstraint("principal_id", "dedupe_key", name="uq_awareness_events_dedupe"),
    )
    op.create_index("ix_awareness_events_principal", "awareness_events", ["principal_id", "id"])
    op.create_table(
        "thoughts",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "principal_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("principals.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("kind", sa.String(16), nullable=False),
        sa.Column("text", sa.Text, nullable=False),
        sa.Column("salience", sa.Integer, nullable=False, server_default="0"),
        sa.Column("event_ids", postgresql.JSONB, nullable=False, server_default="[]"),
        sa.Column("surfaced", sa.Boolean, nullable=False, server_default=sa.false()),
        sa.Column("model", sa.String(64), nullable=True),
        sa.Column("cost_usd", sa.Float, nullable=False, server_default="0"),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column("dismissed_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index("ix_thoughts_principal_created", "thoughts", ["principal_id", "created_at"])


def downgrade() -> None:
    op.drop_index("ix_thoughts_principal_created", table_name="thoughts")
    op.drop_table("thoughts")
    op.drop_index("ix_awareness_events_principal", table_name="awareness_events")
    op.drop_table("awareness_events")
