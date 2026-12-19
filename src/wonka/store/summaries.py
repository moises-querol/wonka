"""The SQL of issue summaries: pages of issues and counts by repository.

Both read only the columns of `issues`, `runs`, and `pull_requests`, never a
log: `title`, `status`, `pull_request`, and `waiting` are stored as each log
is saved, and partial indexes cover them, so only a page's shown rows are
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
from dataclasses import replace
from datetime import UTC, datetime
from typing import Any, Literal

from wonka.store import pull_requests
from wonka.store.store import (
    EVERY_ISSUE,
    IssueSummary,
    RepositoryCounts,
    RunSummary,
    SummaryFilter,
    SummaryPage,
    SummarySort,
)
from wonka.workspace.log import FINISHED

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
# The issues a count of one part of them reads.
_Part = Literal["all", "unfinished", "finished"]
_FINISHED = frozenset(FINISHED)
_REPOSITORY_ID = (
    "SELECT named.id FROM repositories AS named "
    "WHERE named.host = ? AND named.owner = ? AND named.name = ?"
)


_SUMMARIZED = "(issues.log IS NOT NULL OR issues.plan IS NOT NULL)"
# A page scans `issues` first, by the index it names, whose condition it
# repeats. A filter that can match a finished issue scans `issues_summarized`,
# in the page's order where its columns lead: unnamed, the planner would sort
# the unfinished issues by their own index whole, or a repository's by
# `number` from the table. One of only unfinished issues scans
# `issues_unfinished` and sorts the few it holds, rather than every issue.
_FROM = (
    "FROM issues INDEXED BY {index} CROSS JOIN repositories "
    "ON repositories.id = issues.repository_id "
    f"{pull_requests.JOIN} WHERE repositories.host = ? AND {_SUMMARIZED}"
    "{unfinished}"
)
_FROM_ANY = _FROM.format(index="issues_summarized", unfinished="")
_FROM_UNFINISHED = _FROM.format(
    index="issues_unfinished", unfinished=" AND issues.finished_at IS NULL"
)

_COLUMNS = (
    f"issues.id, {_SLUG}, issues.number, issues.title, issues.status, "
    "issues.pull_request, issues.waiting, issues.created_at, issues.updated_at, "
    "issues.finished_at, "
    + ", ".join(f"pull_requests.{column}" for column in pull_requests.COLUMNS)
)
# Where a page row's sort key starts, after `_COLUMNS`.
_KEY_AT = 10 + len(pull_requests.COLUMNS)
# The latest run of each issue of a page, and how many runs it has.
_LAST_RUNS = (
    "SELECT runs.issue_id, runs.run, runs.trigger, runs.started_at, "
    "runs.finished_at, runs.outcome, "
    "(SELECT COUNT(*) FROM runs AS other WHERE other.issue_id = runs.issue_id) "
    "FROM runs WHERE runs.issue_id IN ({ids}) AND runs.run = "
    "(SELECT MAX(other.run) FROM runs AS other WHERE other.issue_id = runs.issue_id)"
)


def utc(moment: datetime) -> str:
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
        values.extend([utc(where.updated_since)] * 2)
    for clause, moment in (
        ("issues.updated_at < ?", where.updated_before),
        ("issues.finished_at >= ?", where.finished_since),
    ):
        if moment is not None:
            clauses.append(clause)
            values.append(utc(moment))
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
        f"SELECT {_COLUMNS}, {', '.join(keys[:-1])} "
        f"{_FROM_UNFINISHED if where.finished is False else _FROM_ANY} "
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
            runs=runs.get(int(row[0]), (0, None))[0],
            last_run=runs.get(int(row[0]), (0, None))[1],
            condition=pull_requests.condition(row[10:_KEY_AT]),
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


def _reads_pull_requests(each: SummaryFilter) -> bool:
    """Whether `each` reads what was learned of an issue's pull request."""
    return bool(each.checks or each.review or each.mergeable or each.updated_since)


def _part(each: SummaryFilter) -> _Part:
    """Which issues `each` can match. `save_log` sets `finished_at` exactly
    when it saves a status of `FINISHED`, so a filter that needs any other
    status matches only unfinished issues."""
    if each.finished_since is not None:
        return "finished"
    if (
        each.finished is False
        or (each.statuses and each.statuses.isdisjoint(FINISHED))
        or each.not_statuses >= _FINISHED
    ):
        return "unfinished"
    return "all"


def _grouped(
    connection: sqlite3.Connection,
    host: str,
    head: str,
    index: str | None,
    scope: tuple[str, list[object]],
    named: Mapping[str, SummaryFilter],
    where: SummaryFilter,
    names: tuple[str, str] | None,
) -> dict[int, list[Any]]:
    """Per repository id on `host`, its slug, the `head` columns, and how
    many of its issues in `scope` each of `named` matches, of those `where`
    matches."""
    sums: list[str] = []
    values: list[object] = []
    for each in named.values():
        clause, parameters = _where(each, None)
        sums.append(f", SUM(CASE WHEN {clause} THEN 1 ELSE 0 END)")
        values.extend(parameters)
    condition, parameters = _where(where, None)
    # The repository by its id, so the scan seeks to its issues.
    if names is not None:
        condition = f"issues.repository_id = ({_REPOSITORY_ID}) AND {condition}"
        parameters = [host, *names, *parameters]
    # A join SQLite keeps though no column of it is read, which would read
    # each issue's pull request number from its row.
    joined = any(_reads_pull_requests(each) for each in (*named.values(), where))
    indexed = f" INDEXED BY {index}" if index else ""
    # Grouped before the join, so each repository's row is read once.
    rows = connection.execute(
        f"SELECT counted.*, {_SLUG} FROM (SELECT issues.repository_id"  # noqa: S608
        f"{head}{''.join(sums)} FROM issues{indexed}"
        f"{' ' + pull_requests.JOIN if joined else ''} "
        f"WHERE {_SUMMARIZED} AND {scope[0]} AND {condition} "
        "GROUP BY issues.repository_id) AS counted "
        "JOIN repositories ON repositories.id = counted.repository_id "
        "WHERE repositories.host = ?",
        (*values, *scope[1], *parameters, host),
    ).fetchall()
    return {int(row[0]): [row[-1], *row[1:-1]] for row in rows}


def counts(
    connection: sqlite3.Connection,
    host: str,
    names: tuple[str, str] | None,
    named: Mapping[str, SummaryFilter],
    where: SummaryFilter,
) -> list[RepositoryCounts]:
    """Per repository, how many of its issues `where` matches each of `named`
    matches; `names` splits `where.repository`.

    Each filter is counted over only the issues it can match: the unfinished
    ones, those finished since its earliest moment, or else all of them, in
    one query each. Each query names its index: with the statistics of a
    store mostly of finished issues, SQLite picks one that reads every row.
    """
    parts: dict[_Part, dict[str, SummaryFilter]] = {
        "all": {},
        "unfinished": {},
        "finished": {},
    }
    for name, each in named.items():
        if each.repository is not None:
            raise ValueError(
                f"A count names repository {each.repository}; give it to `where`."
            )
        parts[_part(each)][name] = each
    # Only the repository and its last save: the narrow index holds both.
    narrow = not parts["all"] and replace(where, repository=None) == EVERY_ISSUE
    totals = _grouped(
        connection,
        host,
        ", COUNT(*), MAX(issues.updated_at)",
        "issues_by_repository" if narrow else None,
        ("1", []),
        parts["all"],
        where,
        names,
    )
    found = {
        number: dict(zip(parts["all"], row[3:], strict=True))
        for number, row in totals.items()
    }
    others: list[tuple[str, tuple[str, list[object]], _Part]] = [
        ("issues_unfinished", ("issues.finished_at IS NULL", []), "unfinished")
    ]
    if parts["finished"]:
        since = min(
            each.finished_since
            for each in parts["finished"].values()
            if each.finished_since is not None
        )
        finished = "issues.finished_at IS NOT NULL AND issues.finished_at >= ?"
        others.append(("issues_by_finished", (finished, [utc(since)]), "finished"))
    for index, scope, part in others:
        if not parts[part]:
            continue
        rows = _grouped(connection, host, "", index, scope, parts[part], where, names)
        for number, each in found.items():
            sums = rows.get(number, [None, *[0] * len(parts[part])])[1:]
            each.update(zip(parts[part], sums, strict=True))
    return sorted(
        (
            RepositoryCounts(
                slug=str(row[0]),
                issues=int(row[1]),
                updated_at=row[2],
                counts={name: int(found[number][name]) for name in named},
            )
            for number, row in totals.items()
        ),
        key=lambda counted: counted.slug,
    )
