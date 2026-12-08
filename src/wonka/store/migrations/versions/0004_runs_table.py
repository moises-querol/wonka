"""Keep each run of an issue in its own row.

Revision ID: 0004
Revises: 0003
Create Date: 2026-12-08
"""

from __future__ import annotations

import json

import sqlalchemy as sa
from alembic import op

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None

# A frozen copy of version 1 of `wonka.store.runs`: a shipped revision never
# changes, so it does not follow that module.
_COLUMNS = ("run", "trigger", "started_at", "finished_at", "outcome")
_LOGS = sa.text(
    "SELECT issues.id, repositories.owner || '/' || repositories.name || '#' "
    "|| issues.number, issues.log FROM issues "
    "JOIN repositories ON repositories.id = issues.repository_id "
    "WHERE issues.log IS NOT NULL ORDER BY issues.id"
)


def _split(name: str, log: dict[str, object]) -> list[dict[str, object]]:
    """The rows of a log's runs, naming the issue and run that cannot move."""
    runs = log.get("runs", [])
    if not isinstance(runs, list):
        raise ValueError(f"The runs of {name} are no list.")
    rows = []
    seen: set[int] = set()
    for at, run in enumerate(runs):
        number = run.get("run") if isinstance(run, dict) else None
        if not isinstance(number, int) or isinstance(number, bool):
            raise ValueError(f"Run {at + 1} in the log of {name} has no integer run.")
        if number in seen:
            raise ValueError(f"Run {number} repeats in the log of {name}.")
        seen.add(number)
        body = {
            key: value
            for key, value in run.items()
            if key not in _COLUMNS or value is None
        }
        rows.append(
            {column: run.get(column) for column in _COLUMNS}
            | {"body": json.dumps(body)}
        )
    return rows


def upgrade() -> None:
    bind = op.get_bind()
    # Every log is checked before anything moves, so a bad one fails the
    # revision with its issue named and the database at 0003.
    moves = []
    for issue, name, text in bind.execute(_LOGS).fetchall():
        log = json.loads(text)
        if not isinstance(log, dict):
            raise ValueError(f"The log of {name} is no object.")
        rows = _split(name, log)
        log.pop("runs", None)
        moves.append((issue, json.dumps(log), rows))

    op.create_table(
        "runs",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("issue_id", sa.Integer(), nullable=False),
        sa.Column("run", sa.Integer(), nullable=False),
        sa.Column("trigger", sa.Text(), nullable=True),
        sa.Column("started_at", sa.Text(), nullable=True),
        sa.Column("finished_at", sa.Text(), nullable=True),
        sa.Column("outcome", sa.Text(), nullable=True),
        sa.Column("body", sa.Text(), nullable=False),
        sa.ForeignKeyConstraint(
            ["issue_id"],
            ["issues.id"],
            name=op.f("fk_runs_issue_id_issues"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_runs")),
        sa.UniqueConstraint("issue_id", "run", name=op.f("uq_runs_issue_id_run")),
    )
    for issue, log, rows in moves:
        bind.execute(
            sa.text("UPDATE issues SET log = :log WHERE id = :id"),
            {"log": log, "id": issue},
        )
        if rows:
            bind.execute(
                sa.text(
                    "INSERT INTO runs (issue_id, run, trigger, started_at, "
                    "finished_at, outcome, body) VALUES (:issue, :run, :trigger, "
                    ":started_at, :finished_at, :outcome, :body)"
                ),
                [row | {"issue": issue} for row in rows],
            )


def downgrade() -> None:
    """Put each issue's runs back into its log, in run order, and drop `runs`.

    Every log gets `runs`, empty when the issue has none, as every log had
    before the upgrade.
    """
    bind = op.get_bind()
    columns = ", ".join(_COLUMNS)
    for issue, _, text in bind.execute(_LOGS).fetchall():
        rows = bind.execute(
            sa.text(
                f"SELECT {columns}, body FROM runs "  # noqa: S608
                "WHERE issue_id = :id ORDER BY run"
            ),
            {"id": issue},
        ).fetchall()
        log = json.loads(text)
        log["runs"] = [
            {
                **{
                    column: value
                    for column, value in zip(_COLUMNS, row[:-1], strict=True)
                    if value is not None
                },
                **json.loads(row[-1]),
            }
            for row in rows
        ]
        bind.execute(
            sa.text("UPDATE issues SET log = :log WHERE id = :id"),
            {"log": json.dumps(log), "id": issue},
        )
    op.drop_table("runs")
