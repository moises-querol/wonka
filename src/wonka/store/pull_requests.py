"""The SQL of `pull_requests`: what was learned of each issue's pull request.

A row names the pull request it was learned of. Once an issue's log records
another one, the row is stale: it reads as nothing, and the next change
starts from an empty condition and replaces it.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Callable, Sequence
from typing import get_args

from wonka.store.store import Checks, Mergeable, PullRequestCondition, Review

# The condition's fields, in its order, which are also the row's columns.
COLUMNS = (
    "checks",
    "checks_at",
    "review",
    "review_at",
    "mergeable",
    "mergeable_at",
)
# The join that gives each issue the row of its current pull request, if any.
JOIN = (
    "LEFT JOIN pull_requests ON pull_requests.issue_id = issues.id "
    "AND pull_requests.number = issues.pull_request"
)
# The pull request each unfinished issue's log records, read through the
# `issues_unfinished` index; only their logs are read, for the repository
# each pull request is in.
UNFINISHED = (
    "SELECT repositories.owner, repositories.name, issues.number, "
    "json_extract(issues.log, '$.repository'), issues.pull_request "
    "FROM issues INDEXED BY issues_unfinished CROSS JOIN repositories "
    "ON repositories.id = issues.repository_id "
    "WHERE repositories.host = ? AND issues.finished_at IS NULL "
    "AND (issues.log IS NOT NULL OR issues.plan IS NOT NULL) "
    "AND issues.pull_request IS NOT NULL "
    "ORDER BY repositories.owner, repositories.name, issues.number"
)
_VALUES = {"checks": Checks, "review": Review, "mergeable": Mergeable}
_SAVE = (
    f"INSERT INTO pull_requests (issue_id, number, {', '.join(COLUMNS)}, "  # noqa: S608
    "learned_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?) "
    "ON CONFLICT (issue_id) DO UPDATE SET number = excluded.number, "
    + ", ".join(f"{column} = excluded.{column}" for column in COLUMNS)
    + ", learned_at = excluded.learned_at"
)


def condition(row: Sequence[object]) -> PullRequestCondition | None:
    """The condition of a row's `COLUMNS`, None when all of them are."""
    if all(value is None for value in row):
        return None
    return PullRequestCondition(*row)  # type: ignore[arg-type]


def read(connection: sqlite3.Connection, issue_id: int) -> PullRequestCondition | None:
    """What was learned of the issue's current pull request."""
    row = connection.execute(
        f"SELECT {', '.join(f'pull_requests.{c}' for c in COLUMNS)} "  # noqa: S608
        f"FROM issues {JOIN} WHERE issues.id = ?",
        (issue_id,),
    ).fetchone()
    return None if row is None else condition(row)


def learn(
    connection: sqlite3.Connection,
    name: str,
    issue_id: int,
    number: int | None,
    change: Callable[[PullRequestCondition], PullRequestCondition],
    now: str,
) -> PullRequestCondition | None:
    """Keep what `change` makes of the issue's condition, as
    `Store.learn_pull_request` says; `name` is the issue in an error."""
    row = connection.execute(
        "SELECT pull_request FROM issues WHERE id = ? AND log IS NOT NULL",
        (issue_id,),
    ).fetchone()
    current = None if row is None else row[0]
    if current is None or (number is not None and number != current):
        return None
    before = read(connection, issue_id) or PullRequestCondition()
    after = change(before)
    for field, kind in _VALUES.items():
        value = getattr(after, field)
        if value is not None and value not in get_args(kind):
            raise ValueError(f"{name}: no pull request {field} {value!r}.")
    if after != before:
        connection.execute(
            _SAVE,
            (
                issue_id,
                current,
                *(getattr(after, column) for column in COLUMNS),
                now,
            ),
        )
    return after
