"""Read from each issue's log what the inbox shows of it.

Revision ID: 0010
Revises: 0009
Create Date: 2026-12-19
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0010"
down_revision = "0009"
branch_labels = None
depends_on = None

# The columns, in the table's order, with their types and paths, each
# computed as it is read. Both ways copy the table, though SQLite could add
# and drop a VIRTUAL column in place: it appends every added column to the
# line of the last one in the table's SQL, which SQLAlchemy then reflects as
# part of that column's expression, so a later copy of the table would break.
_COLUMNS = (
    ("waiting_phase", sa.Text(), "$.waiting.phase"),
    ("waiting_next_step", sa.Text(), "$.waiting.next_step"),
    ("waiting_since", sa.Text(), "$.waiting.since"),
    ("issue_url", sa.Text(), "$.issue.url"),
    ("pull_request_url", sa.Text(), "$.pull_request.url"),
    ("log_version", sa.Integer(), "$.version"),
)


def upgrade() -> None:
    with op.batch_alter_table("issues", recreate="always") as batch:
        for name, kind, path in _COLUMNS:
            batch.add_column(
                sa.Column(
                    name,
                    kind,
                    sa.Computed(f"json_extract(log, '{path}')", persisted=False),
                    nullable=True,
                )
            )


def downgrade() -> None:
    """Drop the columns; the logs keep the fields, which revision 0009 ignores."""
    with op.batch_alter_table("issues", recreate="always") as batch:
        for name, _, _ in reversed(_COLUMNS):
            batch.drop_column(name)
