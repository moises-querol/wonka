"""Index the merged rows an estimate reads, newest first, and only those.

Revision ID: 0009
Revises: 0008
Create Date: 2026-12-19
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

_MERGED = sa.text("outcome = 'merged'")

revision = "0009"
down_revision = "0008"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_index(
        "history_by_repository",
        "history",
        ["repository_id", "model", "planned_size", "ended_at"],
        sqlite_where=_MERGED,
    )
    op.create_index(
        "history_by_model",
        "history",
        ["model", "planned_size", "ended_at"],
        sqlite_where=_MERGED,
    )


def downgrade() -> None:
    op.drop_index("history_by_model", table_name="history")
    op.drop_index("history_by_repository", table_name="history")
