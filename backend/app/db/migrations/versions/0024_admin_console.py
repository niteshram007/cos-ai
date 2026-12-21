# ruff: noqa: E501
"""admin console: per-person monthly AI limits, top-ups, requests for more, organisation settings

Additive only: one nullable column and three new tables.

Revision ID: 0024
Revises: 0023
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0024"
down_revision: str | None = "0023"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # Empty = the organisation's default limit; 0 = no limit; otherwise this person's limit (USD).
    op.add_column(
        "access_grants", sa.Column("ai_monthly_cap_usd", sa.Numeric(10, 2), nullable=True)
    )

    op.create_table(
        "ai_allowance_topups",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "principal_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("principals.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("month", sa.Date(), nullable=False),  # first day of the month (UTC)
        sa.Column("amount_usd", sa.Numeric(10, 2), nullable=False),
        sa.Column("reason", sa.String(300), nullable=True),
        sa.Column(
            "granted_by",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("principals.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("request_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
    )
    op.create_index(
        "ix_ai_allowance_topups_principal_month", "ai_allowance_topups", ["principal_id", "month"]
    )

    op.create_table(
        "ai_allowance_requests",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "principal_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("principals.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("month", sa.Date(), nullable=False),
        sa.Column("amount_usd", sa.Numeric(10, 2), nullable=False),
        sa.Column("reason", sa.String(500), nullable=True),
        sa.Column(
            "status", sa.String(16), server_default="pending", nullable=False
        ),  # pending|approved|declined|withdrawn
        sa.Column("decision", sa.String(16), nullable=True),  # topup | raise
        sa.Column("granted_usd", sa.Numeric(10, 2), nullable=True),
        sa.Column(
            "decided_by",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("principals.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("decided_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("note", sa.String(300), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
    )
    op.create_index(
        "ix_ai_allowance_requests_status", "ai_allowance_requests", ["status", "created_at"]
    )
    op.create_index(
        "ix_ai_allowance_requests_principal_month",
        "ai_allowance_requests",
        ["principal_id", "month"],
    )

    op.create_table(
        "org_settings",
        sa.Column("key", sa.String(64), primary_key=True),
        sa.Column("value", postgresql.JSONB(), nullable=False),
        sa.Column(
            "updated_by",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("principals.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
    )


def downgrade() -> None:
    op.drop_table("org_settings")
    op.drop_index("ix_ai_allowance_requests_principal_month", table_name="ai_allowance_requests")
    op.drop_index("ix_ai_allowance_requests_status", table_name="ai_allowance_requests")
    op.drop_table("ai_allowance_requests")
    op.drop_index("ix_ai_allowance_topups_principal_month", table_name="ai_allowance_topups")
    op.drop_table("ai_allowance_topups")
    op.drop_column("access_grants", "ai_monthly_cap_usd")
