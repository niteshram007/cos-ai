# ruff: noqa: E501
"""two-step verification

Revision ID: 0012
Revises: 0011
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0012"
down_revision: str | None = "0011"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("access_grants", sa.Column("mfa_secret", sa.LargeBinary(), nullable=True))
    op.add_column(
        "access_grants", sa.Column("mfa_enabled_at", sa.DateTime(timezone=True), nullable=True)
    )
    op.add_column("access_grants", sa.Column("mfa_last_step", sa.BigInteger(), nullable=True))
    op.add_column(
        "access_grants",
        sa.Column("mfa_recovery", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
    )


def downgrade() -> None:
    for col in ("mfa_recovery", "mfa_last_step", "mfa_enabled_at", "mfa_secret"):
        op.drop_column("access_grants", col)
