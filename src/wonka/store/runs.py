"""The runs of an issue's log, which the SQLite store keeps in `runs`.

The store splits a log's runs out when it saves the log and joins them back
when it reads it, so callers see one log. A run's `run`, `trigger`,
`started_at`, `finished_at`, and `outcome` are columns, and `body` is the
rest of the run as JSON. A key of a column whose value is null stays in
`body`, so a run without the key reads back without it.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Mapping, Sequence

# The keys of a run kept as columns, in the order a run lists them.
COLUMNS = ("run", "trigger", "started_at", "finished_at", "outcome")
# A run as its row holds it: its columns in `COLUMNS` order, then its body.
RunRow = tuple[object, ...]

_READ = (
    f"SELECT {', '.join(COLUMNS)}, body FROM runs "  # noqa: S608
    "WHERE issue_id = ? ORDER BY run"
)
_SAVE = (
    f"INSERT INTO runs (issue_id, {', '.join(COLUMNS)}, body) "  # noqa: S608
    "VALUES (?, ?, ?, ?, ?, ?, ?) ON CONFLICT (issue_id, run) DO UPDATE SET "
    + ", ".join(f"{column} = excluded.{column}" for column in (*COLUMNS[1:], "body"))
)


def split(
    name: str, log: Mapping[str, object]
) -> tuple[dict[str, object], list[RunRow]]:
    """The log without its runs, and its runs as rows.

    `name` is the issue as `owner/repository#N`, which an error names. A log
    without `runs` has none.
    """
    runs = log.get("runs", [])
    if not isinstance(runs, list):
        raise ValueError(f"The runs of {name} are no list.")
    rows: list[RunRow] = []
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
            if key not in COLUMNS or value is None
        }
        rows.append(
            (number, *(run.get(column) for column in COLUMNS[1:]), json.dumps(body))
        )
    fields = {key: value for key, value in log.items() if key != "runs"}
    return fields, rows


def join(fields: dict[str, object], rows: Sequence[Sequence[object]]) -> None:
    """Put the runs of `rows`, as `read` gives them, back into a log."""
    fields["runs"] = [
        {
            **{
                column: value
                for column, value in zip(COLUMNS, row[:-1], strict=True)
                if value is not None
            },
            **json.loads(str(row[-1])),
        }
        for row in rows
    ]


def read(connection: sqlite3.Connection, issue_id: int) -> list[RunRow]:
    """An issue's runs in run order."""
    return [tuple(row) for row in connection.execute(_READ, (issue_id,))]


def save(connection: sqlite3.Connection, issue_id: int, rows: Sequence[RunRow]) -> None:
    """Write the runs that changed or are new, and delete those `rows` lacks."""
    stored = {row[0]: row for row in read(connection, issue_id)}
    connection.executemany(
        _SAVE, [(issue_id, *row) for row in rows if stored.get(row[0]) != row]
    )
    gone = set(stored) - {row[0] for row in rows}
    connection.executemany(
        "DELETE FROM runs WHERE issue_id = ? AND run = ?",
        [(issue_id, number) for number in gone],
    )
