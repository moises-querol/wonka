"""Remember when the last `work` pass finished.

Revision ID: 0013
Revises: 0012
Create Date: 2026-12-19
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0013"
down_revision = "0012"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "last_pass",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("finished_at", sa.Text(), nullable=False),
        sa.CheckConstraint("id = 1", name=op.f("ck_last_pass_id")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_last_pass")),
    )


def downgrade() -> None:
    op.drop_table("last_pass")
