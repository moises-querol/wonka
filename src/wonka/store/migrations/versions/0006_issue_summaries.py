"""Store the columns issue summaries read, and index them.

Revision ID: 0006
Revises: 0005
Create Date: 2026-12-08
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0006"
down_revision = "0005"
branch_labels = None
depends_on = None

# The columns computed from the log, in the table's order, with their paths
# and types. SQLite cannot change how a generated column is kept, so both ways
# drop them all and add them again, in this order, as the table is copied.
_COLUMNS = (
    ("title", sa.Text(), "$.issue.title"),
    ("status", sa.Text(), "$.status"),
    ("branch", sa.Text(), "$.branch"),
    ("pull_request", sa.Integer(), "$.pull_request.number"),
    ("waiting", sa.Text(), "$.waiting.situation"),
)
# The columns this revision stores; `branch` stays computed as it is read.
_STORED = {"title", "status", "pull_request", "waiting"}


def _computed(stored: set[str]) -> None:
    with op.batch_alter_table("issues", recreate="always") as batch:
        for name, _, _ in _COLUMNS:
            batch.drop_column(name)
        for name, kind, path in _COLUMNS:
            batch.add_column(
                sa.Column(
                    name,
                    kind,
                    sa.Computed(
                        f"json_extract(log, '{path}')", persisted=name in stored
                    ),
                    nullable=True,
                )
            )


def upgrade() -> None:
    _computed(_STORED)
    op.create_index(
        "issues_summarized",
        "issues",
        [
            "updated_at",
            "repository_id",
            "status",
            "finished_at",
            "waiting",
            "pull_request",
            "number",
            "created_at",
            "title",
        ],
        sqlite_where=sa.text("log IS NOT NULL OR plan IS NOT NULL"),
    )


def downgrade() -> None:
    """Drop the index and compute every column as it is read again."""
    op.drop_index("issues_summarized", table_name="issues")
    _computed(set())
