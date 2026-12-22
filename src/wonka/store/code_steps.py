"""The processes that ran an issue's clone's code, which the SQLite store keeps
in `code_steps`, one row each.

A step is added as it starts and updated as it ends, under the run under way
if there is one, so no save of the issue's log reads or writes them. A step
reads back with the keys it had: `step`, `command`, `image`, `exit_code`,
`timed_out`, and `output_tail` always, and `error`, `started_at`, and
`finished_at` once they are set.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Mapping

# The keys of a step, in the order of its columns.
COLUMNS = (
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
# The keys a step reads back with even when they are null.
_ALWAYS = frozenset(
    ("step", "command", "image", "exit_code", "timed_out", "output_tail")
)
# The keys that change once a step has started.
_ENDING = COLUMNS[3:]
# A step as `read` gives it: its run's number, or None outside a run, and the step.
StepRow = tuple[int | None, dict[str, object]]

_ADD = (
    f"INSERT INTO code_steps (issue_id, run_id, {', '.join(COLUMNS)}) "  # noqa: S608
    f"VALUES (?, ?, {', '.join('?' * len(COLUMNS))})"
)
_UPDATE = (
    "UPDATE code_steps SET "  # noqa: S608
    + ", ".join(f"{column} = ?" for column in _ENDING)
    + " WHERE id = ? AND issue_id = ?"
)
_READ = (
    "SELECT runs.run, "  # noqa: S608
    + ", ".join(f"code_steps.{column}" for column in COLUMNS)
    + " FROM code_steps LEFT JOIN runs ON runs.id = code_steps.run_id "
    "WHERE code_steps.issue_id = ? ORDER BY code_steps.id"
)


def _values(entry: Mapping[str, object], columns: tuple[str, ...]) -> list[object]:
    return [
        json.dumps(entry["command"]) if column == "command" else entry.get(column)
        for column in columns
    ]


def add(
    connection: sqlite3.Connection,
    name: str,
    issue_id: int,
    run: int | None,
    entry: Mapping[str, object],
) -> int:
    """Add a step under the issue's run `run`, or outside any run; return its id.

    `name` is the issue as `owner/repository#N`, which an error names.
    """
    run_id = None
    if run is not None:
        row = connection.execute(
            "SELECT id FROM runs WHERE issue_id = ? AND run = ?", (issue_id, run)
        ).fetchone()
        if row is None:
            raise ValueError(f"{name} has no run {run} for a code step to be in.")
        run_id = int(row[0])
    cursor = connection.execute(_ADD, (issue_id, run_id, *_values(entry, COLUMNS)))
    if cursor.lastrowid is None:
        raise ValueError(f"The code step of {name} was not added.")
    return cursor.lastrowid


def update(
    connection: sqlite3.Connection,
    name: str,
    issue_id: int,
    step_id: int,
    entry: Mapping[str, object],
) -> None:
    """Save how the step `step_id` of the issue ended, or got to."""
    changed = connection.execute(
        _UPDATE, (*_values(entry, _ENDING), step_id, issue_id)
    ).rowcount
    if not changed:
        raise ValueError(f"{name} has no code step {step_id}.")


def read(connection: sqlite3.Connection, issue_id: int) -> list[StepRow]:
    """An issue's steps in the order they started, each with its run's number."""
    return [
        (
            row[0],
            {
                column: (
                    json.loads(value)
                    if column == "command"
                    else bool(value)
                    if column == "timed_out"
                    else value
                )
                for column, value in zip(COLUMNS, row[1:], strict=True)
                if column in _ALWAYS or value is not None
            },
        )
        for row in connection.execute(_READ, (issue_id,))
    ]
