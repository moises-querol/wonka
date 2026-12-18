"""Index the issues each part of a count reads.

Revision ID: 0008
Revises: 0007
Create Date: 2026-12-17
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0008"
down_revision = "0007"
branch_labels = None
depends_on = None

_SUMMARIZED = "log IS NOT NULL OR plan IS NOT NULL"


def upgrade() -> None:
    op.drop_index("issues_by_finished", table_name="issues")
    op.create_index(
        "issues_by_finished",
        "issues",
        ["finished_at", "repository_id", "status"],
        sqlite_where=sa.text(f"finished_at IS NOT NULL AND ({_SUMMARIZED})"),
    )
    op.create_index(
        "issues_by_repository",
        "issues",
        ["repository_id", "updated_at"],
        sqlite_where=sa.text(_SUMMARIZED),
    )
    op.create_index(
        "issues_unfinished",
        "issues",
        [
            "repository_id",
            "status",
            "waiting",
            "pull_request",
            "updated_at",
            "finished_at",
            "title",
        ],
        sqlite_where=sa.text(f"finished_at IS NULL AND ({_SUMMARIZED})"),
    )


def downgrade() -> None:
    """Drop the count indexes and index every finished issue by when again."""
    op.drop_index("issues_unfinished", table_name="issues")
    op.drop_index("issues_by_repository", table_name="issues")
    op.drop_index("issues_by_finished", table_name="issues")
    op.create_index(
        "issues_by_finished",
        "issues",
        ["finished_at"],
        sqlite_where=sa.text("finished_at IS NOT NULL"),
    )
