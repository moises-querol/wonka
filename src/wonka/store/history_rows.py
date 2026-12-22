"""The SQL of the `history` table: the rows written, and the reads of them."""

from __future__ import annotations

import sqlite3
from collections.abc import Sequence

from wonka.store.store import HistoryKey, HistoryRow, MergedRow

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
# The newest merged rows of one key: each walks its index range,
# already in `ended_at` order, and stops at the limit. A repository's rows
# lead with `repository_id`; an owner's lead with the model and size, since
# a list of repositories on the leading column would lose the order.
_MERGED = (
    "SELECT tokens, working_seconds, started_at, ended_at "
    "FROM history INDEXED BY {index} WHERE repository_id {repositories} "
    "AND model = ? AND planned_size = ? AND outcome = 'merged' "
    # `toolchains` is a sorted list joined by commas; LIKE would read `_`.
    "AND instr(',' || toolchains || ',', ',' || ? || ',') > 0 "
    "ORDER BY ended_at DESC LIMIT ?"
)
PROJECT = _MERGED.format(
    index="history_by_repository",
    repositories="= (SELECT id FROM repositories "
    "WHERE host = ? AND owner = ? AND name = ?)",
)
OWNER = _MERGED.format(
    index="history_by_model",
    repositories="IN (SELECT id FROM repositories WHERE host = ? AND owner = ?)",
)


# A repository's rows, through the primary key's leading columns.
REPOSITORY = (
    f"SELECT {', '.join(COLUMNS)} FROM history "  # noqa: S608
    "WHERE repository_id = (SELECT id FROM repositories "
    "WHERE host = ? AND owner = ? AND name = ?) ORDER BY number, model"
)


def repository(
    connection: sqlite3.Connection, slug: str, names: Sequence[str]
) -> list[HistoryRow]:
    """The rows of `slug`, whose host, owner, and name are `names`."""
    found = []
    for row in connection.execute(REPOSITORY, tuple(names)).fetchall():
        values = dict(zip(COLUMNS, row, strict=True))
        toolchains = str(values.pop("toolchains"))
        found.append(
            HistoryRow(
                slug=slug,
                toolchains=tuple(toolchains.split(",")) if toolchains else (),
                **values,
            )
        )
    return found


def merged(
    connection: sqlite3.Connection,
    query: str,
    repository: Sequence[str],
    key: HistoryKey,
    limit: int,
) -> list[MergedRow]:
    """The rows of `PROJECT` or `OWNER` for the repository's names and a key."""
    rows = connection.execute(
        query, (*repository, key.model, key.size, key.toolchain, limit)
    ).fetchall()
    return [MergedRow(*row) for row in rows]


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
