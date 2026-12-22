"""Remember when the last clean-up finished.

Revision ID: 0014
Revises: 0013
Create Date: 2026-12-22
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0014"
down_revision = "0013"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "last_clean",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("finished_at", sa.Text(), nullable=False),
        sa.CheckConstraint("id = 1", name=op.f("ck_last_clean_id")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_last_clean")),
    )


def downgrade() -> None:
    op.drop_table("last_clean")
