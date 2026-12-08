"""Keep what was learned of each pull request.

Revision ID: 0007
Revises: 0006
Create Date: 2026-12-08
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0007"
down_revision = "0006"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "pull_requests",
        sa.Column("issue_id", sa.Integer(), nullable=False),
        sa.Column("number", sa.Integer(), nullable=False),
        sa.Column("checks", sa.Text(), nullable=True),
        sa.Column("checks_at", sa.Text(), nullable=True),
        sa.Column("review", sa.Text(), nullable=True),
        sa.Column("review_at", sa.Text(), nullable=True),
        sa.Column("mergeable", sa.Text(), nullable=True),
        sa.Column("mergeable_at", sa.Text(), nullable=True),
        sa.Column("learned_at", sa.Text(), nullable=False),
        sa.CheckConstraint(
            "checks IN ('passing', 'failing', 'pending')",
            name=op.f("ck_pull_requests_checks"),
        ),
        sa.CheckConstraint(
            "review IN ('approved', 'changes_requested', 'none')",
            name=op.f("ck_pull_requests_review"),
        ),
        sa.CheckConstraint(
            "mergeable IN ('clean', 'conflict', 'unknown')",
            name=op.f("ck_pull_requests_mergeable"),
        ),
        sa.ForeignKeyConstraint(
            ["issue_id"],
            ["issues.id"],
            name=op.f("fk_pull_requests_issue_id_issues"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("issue_id", name=op.f("pk_pull_requests")),
    )
    op.create_index("pull_requests_by_learned", "pull_requests", ["learned_at"])


def downgrade() -> None:
    """Drop what was learned of pull requests; GitHub still holds it."""
    op.drop_index("pull_requests_by_learned", table_name="pull_requests")
    op.drop_table("pull_requests")
