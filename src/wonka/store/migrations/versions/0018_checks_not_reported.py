"""Keep the required checks that have not reported yet in a column of `issues`.

Revision ID: 0018
Revises: 0017
Create Date: 2026-12-23
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0018"
down_revision = "0017"
branch_labels = None
depends_on = None


# Both ways copy the table, as `ALTER TABLE` adds a column only at the end.
def upgrade() -> None:
    with op.batch_alter_table("issues", recreate="always") as batch:
        batch.add_column(
            sa.Column("checks_not_reported", sa.Text(), nullable=True),
            insert_after="superseded_work",
        )


def downgrade() -> None:
    """Drop the column; the next read of a pull request's checks fills it again."""
    with op.batch_alter_table("issues", recreate="always") as batch:
        batch.drop_column("checks_not_reported")
