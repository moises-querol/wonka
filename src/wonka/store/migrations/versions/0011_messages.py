"""Remember the last message a `work` pass printed on each subject.

Revision ID: 0011
Revises: 0010
Create Date: 2026-12-19
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0011"
down_revision = "0010"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "messages",
        sa.Column("subject", sa.Text(), nullable=False),
        sa.Column("digest", sa.Text(), nullable=False),
        sa.PrimaryKeyConstraint("subject", name=op.f("pk_messages")),
    )


def downgrade() -> None:
    op.drop_table("messages")
