"""Read from each issue's log whether it waits for a person.

Revision ID: 0005
Revises: 0004
Create Date: 2026-12-08
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0005"
down_revision = "0004"
branch_labels = None
depends_on = None


# Both ways copy the table, though SQLite could alter it in place: a column
# SQLite adds is appended to the line of the last one in the table's SQL,
# which SQLAlchemy then reads as part of that column's expression.
def upgrade() -> None:
    with op.batch_alter_table("issues", recreate="always") as batch:
        batch.add_column(
            sa.Column(
                "waiting",
                sa.Text(),
                sa.Computed(
                    "json_extract(log, '$.waiting.situation')", persisted=False
                ),
                nullable=True,
            )
        )


def downgrade() -> None:
    """Drop the column; the logs keep the field, which revision 0004 ignores."""
    with op.batch_alter_table("issues", recreate="always") as batch:
        batch.drop_column("waiting")
