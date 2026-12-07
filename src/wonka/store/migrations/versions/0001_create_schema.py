"""Create the schema.

Revision ID: 0001
Revises:
Create Date: 2026-11-25
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0001"
down_revision = None
branch_labels = None
depends_on = None


# Times are ISO 8601 UTC text. `tables.py` explains each table.
def upgrade() -> None:
    op.create_table(
        "outages",
        sa.Column("model", sa.Text(), nullable=False),
        sa.Column("reason", sa.Text(), nullable=False),
        sa.Column("detail", sa.Text(), nullable=True),
        sa.Column("since", sa.Text(), nullable=False),
        sa.CheckConstraint(
            "reason IN "
            "('out_of_credit', 'unavailable', 'rate_limited', 'unauthorized')",
            name=op.f("ck_outages_reason"),
        ),
        sa.PrimaryKeyConstraint("model", name=op.f("pk_outages")),
    )
    op.create_table(
        "repositories",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("host", sa.Text(), nullable=False),
        sa.Column("owner", sa.Text(), nullable=False),
        sa.Column("name", sa.Text(), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_repositories")),
        sa.UniqueConstraint(
            "host", "owner", "name", name=op.f("uq_repositories_host_owner_name")
        ),
    )
    op.create_table(
        "baselines",
        sa.Column("repository_id", sa.Integer(), nullable=False),
        sa.Column("tree", sa.Text(), nullable=False),
        sa.Column("updated_at", sa.Text(), nullable=False),
        sa.ForeignKeyConstraint(
            ["repository_id"],
            ["repositories.id"],
            name=op.f("fk_baselines_repository_id_repositories"),
        ),
        sa.PrimaryKeyConstraint("repository_id", name=op.f("pk_baselines")),
    )
    op.create_table(
        "budgets",
        sa.Column("repository_id", sa.Integer(), nullable=False),
        sa.Column("day", sa.Text(), nullable=False),
        sa.Column("tokens", sa.Integer(), nullable=False),
        sa.CheckConstraint("tokens >= 0", name=op.f("ck_budgets_tokens")),
        sa.ForeignKeyConstraint(
            ["repository_id"],
            ["repositories.id"],
            name=op.f("fk_budgets_repository_id_repositories"),
        ),
        sa.PrimaryKeyConstraint("repository_id", "day", name=op.f("pk_budgets")),
    )
    op.create_table(
        "issues",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("repository_id", sa.Integer(), nullable=False),
        sa.Column("number", sa.Integer(), nullable=False),
        sa.Column("parent_id", sa.Integer(), nullable=True),
        sa.Column("log", sa.Text(), nullable=True),
        sa.Column("plan", sa.Text(), nullable=True),
        sa.Column("created_at", sa.Text(), nullable=False),
        sa.Column("updated_at", sa.Text(), nullable=False),
        sa.Column("finished_at", sa.Text(), nullable=True),
        sa.Column(
            "title",
            sa.Text(),
            sa.Computed("json_extract(log, '$.issue.title')", persisted=False),
            nullable=True,
        ),
        sa.Column(
            "status",
            sa.Text(),
            sa.Computed("json_extract(log, '$.status')", persisted=False),
            nullable=True,
        ),
        sa.Column(
            "branch",
            sa.Text(),
            sa.Computed("json_extract(log, '$.branch')", persisted=False),
            nullable=True,
        ),
        sa.Column(
            "pull_request",
            sa.Integer(),
            sa.Computed("json_extract(log, '$.pull_request.number')", persisted=False),
            nullable=True,
        ),
        sa.ForeignKeyConstraint(
            ["parent_id"],
            ["issues.id"],
            name=op.f("fk_issues_parent_id_issues"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["repository_id"],
            ["repositories.id"],
            name=op.f("fk_issues_repository_id_repositories"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_issues")),
        sa.UniqueConstraint(
            "repository_id", "number", name=op.f("uq_issues_repository_id_number")
        ),
    )
    op.create_index(
        "issues_by_finished",
        "issues",
        ["finished_at"],
        sqlite_where=sa.text("finished_at IS NOT NULL"),
    )
    op.create_index(
        "issues_by_parent",
        "issues",
        ["parent_id"],
        sqlite_where=sa.text("parent_id IS NOT NULL"),
    )
    op.create_table(
        "lessons",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("repository_id", sa.Integer(), nullable=False),
        sa.Column("kind", sa.Text(), nullable=False),
        sa.Column("status", sa.Text(), server_default="active", nullable=False),
        sa.Column("origin", sa.Text(), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("lesson", sa.Text(), nullable=False),
        sa.Column("source_issue_id", sa.Integer(), nullable=True),
        sa.Column("source_url", sa.Text(), nullable=True),
        sa.Column("created_at", sa.Text(), nullable=False),
        sa.Column("updated_at", sa.Text(), nullable=False),
        sa.CheckConstraint(
            "(origin = 'learned') = (source_issue_id IS NOT NULL)",
            name=op.f("ck_lessons_source"),
        ),
        sa.CheckConstraint(
            "kind IN ('implement', 'review')", name=op.f("ck_lessons_kind")
        ),
        sa.CheckConstraint(
            "origin IN ('learned', 'compiled', 'person')",
            name=op.f("ck_lessons_origin"),
        ),
        sa.CheckConstraint(
            "status IN ('active', 'archived', 'disabled')",
            name=op.f("ck_lessons_status"),
        ),
        sa.ForeignKeyConstraint(
            ["repository_id"],
            ["repositories.id"],
            name=op.f("fk_lessons_repository_id_repositories"),
        ),
        sa.ForeignKeyConstraint(
            ["source_issue_id"],
            ["issues.id"],
            name=op.f("fk_lessons_source_issue_id_issues"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_lessons")),
    )
    op.create_index(
        "lessons_of_repository",
        "lessons",
        ["repository_id", "kind", "status", "position"],
    )
    op.create_index(
        "lessons_by_source",
        "lessons",
        ["source_issue_id"],
        sqlite_where=sa.text("source_issue_id IS NOT NULL"),
    )


def downgrade() -> None:
    # Children first; a table's indexes go with it.
    for table in (
        "lessons",
        "issues",
        "budgets",
        "baselines",
        "repositories",
        "outages",
    ):
        op.drop_table(table)
