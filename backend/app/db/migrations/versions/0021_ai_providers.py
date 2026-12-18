# ruff: noqa: E501
"""AI providers: the organisation's OpenAI-compatible endpoints and each person's AI model choice

Revision ID: 0021
Revises: 0020
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0021"
down_revision: str | None = "0020"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "ai_endpoints",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("name", sa.String(80), nullable=False, unique=True),
        sa.Column("base_url", sa.String(500), nullable=False),
        sa.Column("model", sa.String(200), nullable=False),
        sa.Column("api_key", sa.LargeBinary()),
        sa.Column("key_hint", sa.String(8)),
        sa.Column("tools", sa.Boolean(), server_default=sa.true(), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
    )
    op.add_column(
        "access_grants",
        sa.Column("ai_provider", sa.String(16), server_default="org", nullable=False),
    )
    op.add_column(
        "access_grants",
        sa.Column(
            "ai_endpoint_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("ai_endpoints.id", ondelete="SET NULL"),
        ),
    )
    op.add_column("access_grants", sa.Column("ai_api_key", sa.LargeBinary()))
    op.add_column("access_grants", sa.Column("ai_key_hint", sa.String(8)))
    op.add_column("access_grants", sa.Column("ai_set_by", sa.String(8)))


def downgrade() -> None:
    for column in ("ai_set_by", "ai_key_hint", "ai_api_key", "ai_endpoint_id", "ai_provider"):
        op.drop_column("access_grants", column)
    op.drop_table("ai_endpoints")
