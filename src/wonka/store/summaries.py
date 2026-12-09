"""The SQL of issue summaries: pages of issues and counts by repository.

Both read only the columns of `issues`, `runs`, and `pull_requests`, never a
log: `title`, `status`, `pull_request`, and `waiting` are stored as each log
is saved, and `issues_summarized` covers them all, so only the shown rows are
read whole; each issue's pull request row is found by its key.
A page is read by keyset: its cursor holds the sort key of its last row, so
the next page starts after it however many rows came before.
"""

from __future__ import annotations

import base64
import binascii
import json
import sqlite3
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime

from wonka.store import pull_requests
from wonka.store.store import (
    IssueSummary,
    RepositoryCounts,
    RunSummary,
    SummaryFilter,
    SummaryPage,
    SummarySort,
)

_SLUG = "repositories.owner || '/' || repositories.name"
# The expressions each order sorts by, all in one direction, before the row.
_KEYS: dict[SummarySort, tuple[str, ...]] = {
    "updated": ("issues.updated_at",),
    "created": ("issues.created_at",),
    "number": ("issues.number",),
    "title": ("COALESCE(issues.title, '') COLLATE NOCASE",),
    "status": ("COALESCE(issues.status, '')", "issues.updated_at"),
    "repository": (_SLUG, "issues.number"),
}
# `CROSS JOIN` makes SQLite scan `issues` first, by `issues_summarized`, whose
# condition the query repeats so the planner can use it.
_FROM = (
    "FROM issues CROSS JOIN repositories ON repositories.id = issues.repository_id "
    f"{pull_requests.JOIN} WHERE repositories.host = ? "
    "AND (issues.log IS NOT NULL OR issues.plan IS NOT NULL)"
)
# When the issue's pull request was opened, read by `runs`' unique index: the
# first run to finish having pushed its work, with one of the outcomes
# `wonka.apply` records for that, opened it.
_OPENED = (
    "(SELECT MIN(runs.finished_at) FROM runs WHERE runs.issue_id = issues.id "
    "AND runs.outcome IN ('published', 'stalled', 'updated'))"
)
_COLUMNS = (
    f"issues.id, {_SLUG}, issues.number, issues.title, issues.status, "
    "issues.pull_request, issues.waiting, issues.created_at, issues.updated_at, "
    f"issues.finished_at, {_OPENED}, "
    + ", ".join(f"pull_requests.{column}" for column in pull_requests.COLUMNS)
)
# Where a page row's pull request condition and its sort key start.
_CONDITION_AT = 11
_KEY_AT = _CONDITION_AT + len(pull_requests.COLUMNS)
# The latest run of each issue of a page, and how many runs it has.
_LAST_RUNS = (
    "SELECT runs.issue_id, runs.run, runs.trigger, runs.started_at, "
    "runs.finished_at, runs.outcome, "
    "(SELECT COUNT(*) FROM runs AS other WHERE other.issue_id = runs.issue_id) "
    "FROM runs WHERE runs.issue_id IN ({ids}) AND runs.run = "
    "(SELECT MAX(other.run) FROM runs AS other WHERE other.issue_id = runs.issue_id)"
)


def _utc(moment: datetime) -> str:
    """A time as the store writes them, to compare with the ones it holds."""
    return moment.astimezone(UTC).isoformat(timespec="seconds")


def _escaped(text: str) -> str:
    """`text` as a LIKE pattern that matches it anywhere, literally."""
    for special in ("\\", "%", "_"):
        text = text.replace(special, "\\" + special)
    return f"%{text}%"


def _where(
    where: SummaryFilter, names: tuple[str, str] | None
) -> tuple[str, list[object]]:
    """The SQL condition `where` stands for, and its parameters.

    `names` is the owner and name of `where.repository`, which the caller
    splits. An empty filter is `1`, which matches every row.
    """
    clauses: list[str] = []
    values: list[object] = []
    if names is not None:
        clauses.append("repositories.owner = ? AND repositories.name = ?")
        values.extend(names)
    if where.statuses:
        clauses.append(f"issues.status IN ({', '.join('?' * len(where.statuses))})")
        values.extend(sorted(where.statuses))
    if where.not_statuses:
        marks = ", ".join("?" * len(where.not_statuses))
        clauses.append(f"issues.status NOT IN ({marks})")
        values.extend(sorted(where.not_statuses))
    for column, wanted in (
        ("finished_at", where.finished),
        ("waiting", where.waiting),
        ("pull_request", where.pull_request),
    ):
        if wanted is not None:
            clauses.append(f"issues.{column} IS {'NOT ' if wanted else ''}NULL")
    if where.title:
        clauses.append("issues.title LIKE ? ESCAPE '\\'")
        values.append(_escaped(where.title))
    for column, wanted in (
        ("checks", where.checks),
        ("review", where.review),
        ("mergeable", where.mergeable),
    ):
        if wanted:
            clauses.append(
                f"pull_requests.{column} IN ({', '.join('?' * len(wanted))})"
            )
            values.extend(sorted(wanted))
    if where.updated_since is not None:
        clauses.append("issues.updated_at >= ? OR pull_requests.learned_at >= ?")
        values.extend([_utc(where.updated_since)] * 2)
    for clause, moment in (
        ("issues.updated_at < ?", where.updated_before),
        ("issues.finished_at >= ?", where.finished_since),
        (f"issues.pull_request IS NOT NULL AND {_OPENED} >= ?", where.opened_since),
    ):
        if moment is not None:
            clauses.append(clause)
            values.append(_utc(moment))
    return " AND ".join(f"({clause})" for clause in clauses) or "1", values


def encode_cursor(sort: SummarySort, descending: bool, key: Sequence[object]) -> str:
    """The cursor after the row whose sort key, its id last, is `key`."""
    text = json.dumps([sort, descending, list(key)], separators=(",", ":"))
    return base64.urlsafe_b64encode(text.encode()).decode().rstrip("=")


def decode_cursor(cursor: str, sort: SummarySort, descending: bool) -> list[object]:
    """The sort key a cursor of this order holds; `ValueError` names any other."""
    try:
        padded = cursor + "=" * (-len(cursor) % 4)
        order, down, key = json.loads(base64.urlsafe_b64decode(padded))
    except (ValueError, TypeError, binascii.Error) as error:
        raise ValueError(f"Not a summary cursor: {cursor}.") from error
    if order != sort or down != descending or not isinstance(key, list):
        raise ValueError(f"The cursor {cursor} is not one of this order.")
    if len(key) != len(_KEYS[sort]) + 1:
        raise ValueError(f"Not a summary cursor: {cursor}.")
    return key


def page(
    connection: sqlite3.Connection,
    host: str,
    names: tuple[str, str] | None,
    where: SummaryFilter,
    sort: SummarySort,
    descending: bool,
    cursor: str | None,
    limit: int,
) -> SummaryPage:
    """A page of summaries on `host`; `names` splits `where.repository`."""
    if limit < 1:
        raise ValueError(f"A page holds at least one summary, not {limit}.")
    keys = (*_KEYS[sort], "issues.id")
    condition, values = _where(where, names)
    after = ""
    if cursor is not None:
        key = decode_cursor(cursor, sort, descending)
        after = (
            f" AND ({', '.join(keys)}) {'<' if descending else '>'} "
            f"({', '.join('?' * len(keys))})"
        )
        values.extend(key)
    direction = " DESC" if descending else ""
    rows = connection.execute(
        f"SELECT {_COLUMNS}, {', '.join(keys[:-1])} {_FROM} "
        f"AND {condition}{after} "
        f"ORDER BY {', '.join(key + direction for key in keys)} LIMIT ?",
        (host, *values, limit + 1),
    ).fetchall()
    shown = rows[:limit]
    runs = _last_runs(connection, [int(row[0]) for row in shown])
    summaries = [
        IssueSummary(
            slug=str(row[1]),
            number=int(row[2]),
            title=row[3],
            status=row[4],
            pull_request=row[5],
            waiting=row[6],
            created_at=str(row[7]),
            updated_at=str(row[8]),
            finished_at=row[9],
            opened_at=row[10],
            runs=runs.get(int(row[0]), (0, None))[0],
            last_run=runs.get(int(row[0]), (0, None))[1],
            condition=pull_requests.condition(row[_CONDITION_AT:_KEY_AT]),
        )
        for row in shown
    ]
    following = None
    if len(rows) > limit:
        last = shown[-1]
        following = encode_cursor(sort, descending, [*last[_KEY_AT:], last[0]])
    return SummaryPage(summaries=summaries, cursor=following)


def _last_runs(
    connection: sqlite3.Connection, ids: Sequence[int]
) -> dict[int, tuple[int, RunSummary]]:
    """The run count and latest run of each issue of `ids` that has runs."""
    if not ids:
        return {}
    rows = connection.execute(
        _LAST_RUNS.format(ids=", ".join("?" * len(ids))), ids
    ).fetchall()
    return {
        int(row[0]): (
            int(row[6]),
            RunSummary(
                run=int(row[1]),
                trigger=row[2],
                started_at=row[3],
                finished_at=row[4],
                outcome=row[5],
            ),
        )
        for row in rows
    }


def counts(
    connection: sqlite3.Connection,
    host: str,
    names: tuple[str, str] | None,
    named: Mapping[str, SummaryFilter],
    where: SummaryFilter,
) -> list[RepositoryCounts]:
    """Per repository, how many of its issues `where` matches each of `named`
    matches, in one pass over them; `names` splits `where.repository`."""
    sums: list[str] = []
    values: list[object] = []
    for each in named.values():
        clause, parameters = _where(each, None)
        if each.repository is not None:
            raise ValueError(
                f"A count names repository {each.repository}; give it to `where`."
            )
        sums.append(f"SUM(CASE WHEN {clause} THEN 1 ELSE 0 END)")
        values.extend(parameters)
    condition, parameters = _where(where, names)
    rows = connection.execute(
        f"SELECT {_SLUG}, COUNT(*), MAX(issues.updated_at)"
        f"{''.join(', ' + total for total in sums)} {_FROM} AND {condition} "
        "GROUP BY repositories.id ORDER BY 1",
        (*values, host, *parameters),
    ).fetchall()
    return [
        RepositoryCounts(
            slug=str(row[0]),
            issues=int(row[1]),
            updated_at=row[2],
            counts={
                name: int(total) for name, total in zip(named, row[3:], strict=True)
            },
        )
        for row in rows
    ]
