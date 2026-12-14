"""The SQL of the `history` table and the rows it reads back."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any, cast

from wonka.store.store import HistoryRow, Outcome

# The columns of a history row after its repository, in `HistoryRow`'s order.
COLUMNS = (
    "number",
    "model",
    "tokens",
    "outcome",
    "planned_size",
    "measured_size",
    "toolchains",
    "runs",
    "working_seconds",
    "review_rounds",
    "pull_request",
    "issue_opened_at",
    "started_at",
    "pull_request_opened_at",
    "ended_at",
)
ADD = (
    f"INSERT INTO history (repository_id, {', '.join(COLUMNS)}, "  # noqa: S608
    f"recorded_at) VALUES ({', '.join('?' * (len(COLUMNS) + 2))}) "
    "ON CONFLICT (repository_id, number, model) DO UPDATE SET "
    + ", ".join(
        f"{column} = excluded.{column}" for column in (*COLUMNS[2:], "recorded_at")
    )
)
READ = (
    "SELECT repositories.owner || '/' || repositories.name, "  # noqa: S608
    f"{', '.join(f'history.{column}' for column in COLUMNS)} "
    "FROM history JOIN repositories ON repositories.id = history.repository_id "
    "WHERE repositories.host = ? AND repositories.owner = ? "
    "ORDER BY repositories.name, history.number, history.model"
)


def read_row(row: Sequence[object]) -> HistoryRow:
    """A history row as `READ` reads it: its slug, then `COLUMNS`."""
    values = dict(zip(COLUMNS, row[1:], strict=True))
    toolchains = str(values.pop("toolchains"))
    return HistoryRow(
        slug=str(row[0]),
        number=int(cast(int, values.pop("number"))),
        model=str(values.pop("model")),
        tokens=int(cast(int, values.pop("tokens"))),
        outcome=cast(Outcome, values.pop("outcome")),
        toolchains=tuple(toolchains.split(",")) if toolchains else (),
        **cast(dict[str, Any], values),
    )


def check(rows: Sequence[HistoryRow]) -> None:
    """Raise `ValueError` naming the issue and model of a negative count."""
    for row in rows:
        counts = (row.tokens, row.runs, row.working_seconds, row.review_rounds)
        if min(counts) < 0:
            raise ValueError(
                f"Cannot keep the history of {row.slug}#{row.number} for "
                f"{row.model}: its tokens, runs, working seconds, and review "
                f"rounds are never negative, but they are {counts}."
            )


def values(row: HistoryRow) -> tuple[object, ...]:
    """The row's values in `COLUMNS` order, as `ADD` binds them."""
    return tuple(
        ",".join(row.toolchains) if column == "toolchains" else getattr(row, column)
        for column in COLUMNS
    )
