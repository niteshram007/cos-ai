# ruff: noqa: E501
"""mind: focus, beliefs (baselines, rule usefulness) and thought outcomes

Revision ID: 0020
Revises: 0019
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0020"
down_revision: str | None = "0019"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "mind_beliefs",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "principal_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("principals.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("kind", sa.String(16), nullable=False),
        sa.Column("key", sa.String(120), nullable=False),
        sa.Column("data", postgresql.JSONB, nullable=False, server_default="{}"),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.UniqueConstraint("principal_id", "kind", "key", name="uq_mind_beliefs_key"),
    )
    op.add_column("thoughts", sa.Column("outcome", sa.String(12)))
    op.add_column("thoughts", sa.Column("outcome_at", sa.DateTime(timezone=True)))
    op.add_column(
        "thoughts", sa.Column("why", postgresql.JSONB, nullable=False, server_default="{}")
    )
    op.add_column("situations", sa.Column("focus_rank", sa.Integer))
    op.add_column(
        "situations", sa.Column("focus_score", sa.Float, nullable=False, server_default="0")
    )
    op.add_column("situations", sa.Column("focused_at", sa.DateTime(timezone=True)))
    op.add_column(
        "situations", sa.Column("why", postgresql.JSONB, nullable=False, server_default="{}")
    )


def downgrade() -> None:
    op.drop_column("situations", "why")
    op.drop_column("situations", "focused_at")
    op.drop_column("situations", "focus_score")
    op.drop_column("situations", "focus_rank")
    op.drop_column("thoughts", "why")
    op.drop_column("thoughts", "outcome_at")
    op.drop_column("thoughts", "outcome")
    op.drop_table("mind_beliefs")
