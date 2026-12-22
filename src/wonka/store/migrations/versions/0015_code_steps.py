"""Keep each process that ran an issue's code in a row of `code_steps`.

Revision ID: 0015
Revises: 0014
Create Date: 2026-12-22
"""

from __future__ import annotations

import json

import sqlalchemy as sa
from alembic import op

revision = "0015"
down_revision = "0014"
branch_labels = None
depends_on = None

# A frozen copy of the first version of `wonka.store.code_steps`: a shipped
# revision never changes, so it does not follow that module.
_COLUMNS = (
    "step",
    "command",
    "image",
    "exit_code",
    "timed_out",
    "output_tail",
    "error",
    "started_at",
    "finished_at",
)
# The keys every step had; the others a step had only when they were set.
_ALWAYS = ("step", "command", "image", "exit_code", "timed_out", "output_tail")
_KINDS: dict[str, tuple[type, ...]] = {
    "step": (str,),
    "command": (list,),
    "image": (str,),
    "exit_code": (int, type(None)),
    "timed_out": (bool,),
    "output_tail": (str,),
    "error": (str,),
    "started_at": (str,),
    "finished_at": (str,),
}
_LOGS = sa.text(
    "SELECT issues.id, repositories.owner || '/' || repositories.name || '#' "
    "|| issues.number, issues.log FROM issues "
    "JOIN repositories ON repositories.id = issues.repository_id "
    "WHERE issues.log IS NOT NULL ORDER BY issues.id"
)


def _rows(name: str, log: dict[str, object]) -> list[dict[str, object]]:
    """The rows of a log's code steps, naming the issue and step that cannot move."""
    steps = log.get("code_steps", [])
    if not isinstance(steps, list):
        raise ValueError(f"The code steps of {name} are no list.")
    rows = []
    for at, step in enumerate(steps, start=1):
        if not isinstance(step, dict):
            raise ValueError(f"Code step {at} in the log of {name} is no object.")
        for key, value in step.items():
            kinds = _KINDS.get(key)
            if kinds is None:
                raise ValueError(
                    f"Code step {at} in the log of {name} has an unknown {key!r}."
                )
            if not isinstance(value, kinds) or (
                isinstance(value, bool) and bool not in kinds
            ):
                raise ValueError(
                    f"Code step {at} in the log of {name} has a {key} of "
                    f"type {type(value).__name__}."
                )
        missing = [key for key in _ALWAYS if key not in step]
        if missing:
            raise ValueError(
                f"Code step {at} in the log of {name} has no {', '.join(missing)}."
            )
        rows.append(
            {column: step.get(column) for column in _COLUMNS}
            | {"command": json.dumps(step["command"])}
        )
    return rows


def upgrade() -> None:
    bind = op.get_bind()
    # Every log is checked before anything moves, so a bad one fails the
    # revision with its issue named and the database at 0014.
    moves = []
    for issue, name, text in bind.execute(_LOGS).fetchall():
        log = json.loads(text)
        if not isinstance(log, dict):
            raise ValueError(f"The log of {name} is no object.")
        if "code_steps" not in log:
            continue
        rows = _rows(name, log)
        del log["code_steps"]
        moves.append((issue, json.dumps(log), rows))

    op.create_table(
        "code_steps",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("issue_id", sa.Integer(), nullable=False),
        sa.Column("run_id", sa.Integer(), nullable=True),
        sa.Column("step", sa.Text(), nullable=False),
        sa.Column("command", sa.Text(), nullable=False),
        sa.Column("image", sa.Text(), nullable=False),
        sa.Column("exit_code", sa.Integer(), nullable=True),
        sa.Column("timed_out", sa.Boolean(), nullable=False),
        sa.Column("output_tail", sa.Text(), nullable=False),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("started_at", sa.Text(), nullable=True),
        sa.Column("finished_at", sa.Text(), nullable=True),
        sa.ForeignKeyConstraint(
            ["issue_id"],
            ["issues.id"],
            name=op.f("fk_code_steps_issue_id_issues"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["run_id"],
            ["runs.id"],
            name=op.f("fk_code_steps_run_id_runs"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_code_steps")),
    )
    op.create_index("code_steps_by_issue", "code_steps", ["issue_id"])
    op.create_index("code_steps_by_run", "code_steps", ["run_id"])
    columns = ", ".join(_COLUMNS)
    values = ", ".join(f":{column}" for column in _COLUMNS)
    for issue, log, rows in moves:
        bind.execute(
            sa.text("UPDATE issues SET log = :log WHERE id = :id"),
            {"log": log, "id": issue},
        )
        if rows:
            # Steps from before this revision ran in no run it can name.
            bind.execute(
                sa.text(
                    f"INSERT INTO code_steps (issue_id, run_id, {columns}) "  # noqa: S608
                    f"VALUES (:issue, NULL, {values})"
                ),
                [row | {"issue": issue} for row in rows],
            )


def downgrade() -> None:
    """Put each issue's code steps back into its log, in the order they were
    saved, and drop `code_steps`. A log gets `code_steps` only when the issue
    has some; an issue with code steps and no log has nowhere to keep them,
    so it fails the downgrade, named."""
    bind = op.get_bind()
    orphan = bind.execute(
        sa.text(
            "SELECT repositories.owner || '/' || repositories.name || '#' "
            "|| issues.number FROM issues "
            "JOIN repositories ON repositories.id = issues.repository_id "
            "WHERE issues.log IS NULL AND EXISTS (SELECT 1 FROM code_steps "
            "WHERE code_steps.issue_id = issues.id) ORDER BY issues.id"
        )
    ).first()
    if orphan is not None:
        raise ValueError(f"{orphan[0]} has code steps but no log to put them in.")
    columns = ", ".join(_COLUMNS)
    for issue, _, text in bind.execute(_LOGS).fetchall():
        rows = bind.execute(
            sa.text(
                f"SELECT {columns} FROM code_steps "  # noqa: S608
                "WHERE issue_id = :id ORDER BY id"
            ),
            {"id": issue},
        ).fetchall()
        if not rows:
            continue
        log = json.loads(text)
        log["code_steps"] = [
            {
                column: (
                    json.loads(value)
                    if column == "command"
                    else bool(value)
                    if column == "timed_out"
                    else value
                )
                for column, value in zip(_COLUMNS, row, strict=True)
                if column in _ALWAYS or value is not None
            }
            for row in rows
        ]
        bind.execute(
            sa.text("UPDATE issues SET log = :log WHERE id = :id"),
            {"log": json.dumps(log), "id": issue},
        )
    op.drop_index("code_steps_by_run", table_name="code_steps")
    op.drop_index("code_steps_by_issue", table_name="code_steps")
    op.drop_table("code_steps")
