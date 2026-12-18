# ruff: noqa: E501
"""AI model requests: a person's own Claude key or endpoint waits for an admin's approval

Revision ID: 0022
Revises: 0021
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0022"
down_revision: str | None = "0021"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("access_grants", sa.Column("ai_custom", postgresql.JSONB()))
    op.add_column("access_grants", sa.Column("ai_request", postgresql.JSONB()))
    op.add_column("access_grants", sa.Column("ai_request_key", sa.LargeBinary()))


def downgrade() -> None:
    for column in ("ai_request_key", "ai_request", "ai_custom"):
        op.drop_column("access_grants", column)
