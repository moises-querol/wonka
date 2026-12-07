"""Keep each finished issue's history.

Revision ID: 0003
Revises: 0002
Create Date: 2026-12-07
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None


# `tables.py` explains the table.
def upgrade() -> None:
    op.create_table(
        "history",
        sa.Column("repository_id", sa.Integer(), nullable=False),
        sa.Column("number", sa.Integer(), nullable=False),
        sa.Column("model", sa.Text(), nullable=False),
        sa.Column("tokens", sa.Integer(), nullable=False),
        sa.Column("outcome", sa.Text(), nullable=False),
        sa.Column("planned_size", sa.Text(), nullable=True),
        sa.Column("measured_size", sa.Text(), nullable=True),
        sa.Column("toolchains", sa.Text(), nullable=False),
        sa.Column("runs", sa.Integer(), nullable=False),
        sa.Column("working_seconds", sa.Integer(), nullable=False),
        sa.Column("review_rounds", sa.Integer(), nullable=False),
        sa.Column("pull_request", sa.Integer(), nullable=True),
        sa.Column("issue_opened_at", sa.Text(), nullable=True),
        sa.Column("started_at", sa.Text(), nullable=True),
        sa.Column("pull_request_opened_at", sa.Text(), nullable=True),
        sa.Column("ended_at", sa.Text(), nullable=True),
        sa.Column("recorded_at", sa.Text(), nullable=False),
        sa.CheckConstraint(
            "outcome IN ('merged', 'closed')", name=op.f("ck_history_outcome")
        ),
        sa.CheckConstraint(
            "tokens >= 0 AND runs >= 0 AND working_seconds >= 0 AND review_rounds >= 0",
            name=op.f("ck_history_counts"),
        ),
        sa.ForeignKeyConstraint(
            ["repository_id"],
            ["repositories.id"],
            name=op.f("fk_history_repository_id_repositories"),
        ),
        sa.PrimaryKeyConstraint(
            "repository_id", "number", "model", name=op.f("pk_history")
        ),
    )


def downgrade() -> None:
    op.drop_table("history")
