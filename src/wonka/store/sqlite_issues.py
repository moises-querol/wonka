"""The SQLite store's issue rows: each issue's log, plan, parent, and when it
finished, and forgetting an issue with its sub-issues."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterable, Mapping, Sequence
from datetime import datetime

from wonka.git import IssueReference
from wonka.plan.document import decode_plan, encode_plan
from wonka.store import code_steps, issue_columns, runs, sqlite_base
from wonka.store.sqlite_base import BY_REPOSITORY, REPOSITORY, SQLiteBase
from wonka.store.summaries import utc
from wonka.workspace.log import FINISHED

ISSUE = f"FROM {BY_REPOSITORY['issues']} WHERE {REPOSITORY} AND issues.number = ?"
ISSUE_ID = f"SELECT issues.id {ISSUE}"
_READ_LOG = (
    "SELECT issues.id, issues.updated_at, "
    + ", ".join(f"issues.{column}" for column in issue_columns.COLUMNS)
    + f" {ISSUE}"
)
# Whether a row with a log or plan finished, in the words of the partial
# indexes `issues_unfinished` and `issues_by_finished`, so a selection may
# read them. The planner would rather read a repository's issues in number
# order, all of them, so the selections name the index they read.
_UNFINISHED = f"issues.finished_at IS NULL AND {issue_columns.STORED}"
_FINISHED = f"issues.finished_at IS NOT NULL AND {issue_columns.STORED}"
_PARENT = (
    "SELECT above.owner || '/' || above.name, parent.number "  # noqa: S608
    "FROM issues AS parent JOIN repositories AS above "
    "ON above.id = parent.repository_id "
    f"WHERE parent.id = (SELECT issues.parent_id {ISSUE})"
)
# A row without a log or plan is a marker, so the first one saved starts it.
_STARTED = (
    "created_at = CASE WHEN issues.status IS NULL AND issues.plan IS NULL "
    "THEN excluded.created_at ELSE issues.created_at END, "
    "updated_at = excluded.updated_at"
)


def _upsert(columns: tuple[str, ...]) -> str:
    """Save `columns` of an issue's row, adding the row if there is none."""
    return (
        "INSERT INTO issues (repository_id, number, created_at, updated_at, "  # noqa: S608
        f"{', '.join(columns)}) VALUES (?, ?, ?, ?, {', '.join('?' * len(columns))}) "
        "ON CONFLICT (repository_id, number) DO UPDATE SET "
        + "".join(f"{column} = excluded.{column}, " for column in columns)
        + _STARTED
    )


_SAVE_LOG = _upsert(issue_columns.COLUMNS)
_SAVE_PLAN = _upsert(("plan",))
_FORGET = (
    "UPDATE issues SET "  # noqa: S608
    + "".join(f"{column} = NULL, " for column in issue_columns.COLUMNS)
    + "plan = NULL WHERE id = ?"
)


class SQLiteIssues(SQLiteBase):
    """Reads and writes the rows of `issues` and the runs of their logs."""

    def _issue_row(self, connection: sqlite3.Connection, issue: IssueReference) -> int:
        """The id of an issue's row, adding an empty one when there is none."""
        repository = self._repository(connection, issue.slug)
        now = sqlite_base.now()
        connection.execute(
            "INSERT INTO issues (repository_id, number, created_at, updated_at) "
            "VALUES (?, ?, ?, ?) ON CONFLICT (repository_id, number) DO NOTHING",
            (repository, issue.number, now, now),
        )
        row = connection.execute(
            ISSUE_ID, (*self._names(issue.slug), issue.number)
        ).fetchone()
        return int(row[0])

    def _save(
        self,
        connection: sqlite3.Connection,
        issue: IssueReference,
        statement: str,
        values: Sequence[object],
        now: str,
        updated_at: str | None = None,
    ) -> None:
        """Save the issue's log or plan; it changed `now` unless `updated_at`
        says when."""
        repository = self._repository(connection, issue.slug)
        connection.execute(
            statement, (repository, issue.number, now, updated_at or now, *values)
        )

    def _listed(
        self,
        slug: str | None,
        condition: str,
        values: Sequence[object] = (),
        index: str | None = None,
    ) -> list[tuple[str, int]]:
        """The `(slug, number)` of the issues `condition` matches, of the
        repository `slug` or of every one on the host, by slug and number.
        `index` names the index of `issues` the selection must read."""
        where, names = (
            ("repositories.host = ?", (self.host.hostname,))
            if slug is None
            else (REPOSITORY, self._names(slug))
        )
        issues = "issues" if index is None else f"issues INDEXED BY {index}"
        with self._reading() as connection:
            rows = connection.execute(
                "SELECT repositories.owner || '/' || repositories.name, "  # noqa: S608
                f"issues.number FROM {issues} "
                "JOIN repositories ON repositories.id = issues.repository_id "
                f"WHERE {where} AND {condition} ORDER BY 1, issues.number",
                (*names, *values),
            ).fetchall()
        return [(slug, int(number)) for slug, number in rows]

    def issues(self, slug: str | None = None) -> list[tuple[str, int]]:
        return self._listed(slug, issue_columns.STORED)

    def unfinished(self, slug: str | None = None) -> list[tuple[str, int]]:
        return self._listed(slug, _UNFINISHED, index="issues_unfinished")

    def finished(self, updated_before: datetime | None = None) -> list[tuple[str, int]]:
        if updated_before is None:
            return self._listed(None, _FINISHED, index="issues_by_finished")
        # Each repository's issues by their last update, of which the old
        # ones are few; `issues_by_finished` has no `updated_at`.
        return self._listed(
            None,
            f"{_FINISHED} AND issues.updated_at <= ?",
            (utc(updated_before),),
            index="issues_by_repository",
        )

    def parent(self, issue: IssueReference) -> IssueReference | None:
        with self._reading() as connection:
            row = connection.execute(
                _PARENT, (*self._names(issue.slug), issue.number)
            ).fetchone()
        if row is None:
            return None
        slug, number = row
        return IssueReference.from_slug(slug, int(number), issue.host)

    def log(self, issue: IssueReference) -> dict[str, object] | None:
        """The log, joined from its columns, with its runs, which `runs`
        keeps, back in it."""
        with self._reading() as connection:
            row = connection.execute(
                _READ_LOG, (*self._names(issue.slug), issue.number)
            ).fetchone()
            if row is None:
                return None
            identifier, updated_at, *values = row
            if values[issue_columns.COLUMNS.index("status")] is None:
                return None
            log = issue_columns.join(values, str(updated_at))
            runs.join(log, runs.read(connection, int(identifier)))
        return log

    def save_log(self, issue: IssueReference, log: Mapping[str, object]) -> None:
        """Save the log's columns, the runs of it that changed, and when the
        issue finished: at the first save of a merged or closed status, until
        a later save has neither. The issue changed when the log's
        `updated_at` says."""
        finished = log.get("status") in FINISHED
        now = sqlite_base.now()
        name = f"{issue.slug}#{issue.number}"
        fields, rows = runs.split(name, log)
        values, updated_at = issue_columns.split(name, fields)
        with self._writing() as connection:
            self._save(connection, issue, _SAVE_LOG, values, now, updated_at)
            runs.save(connection, self._issue_row(connection, issue), rows)
            connection.execute(
                "UPDATE issues SET finished_at = CASE WHEN ? "  # noqa: S608
                "THEN COALESCE(finished_at, ?) ELSE NULL END "
                f"WHERE id = ({ISSUE_ID})",
                (finished, now, *self._names(issue.slug), issue.number),
            )

    def add_code_step(
        self, issue: IssueReference, step: Mapping[str, object], run: int | None
    ) -> int:
        with self._writing() as connection:
            return code_steps.add(
                connection,
                f"{issue.slug}#{issue.number}",
                self._issue_row(connection, issue),
                run,
                step,
            )

    def update_code_step(
        self, issue: IssueReference, step_id: int, step: Mapping[str, object]
    ) -> None:
        with self._writing() as connection:
            code_steps.update(
                connection,
                f"{issue.slug}#{issue.number}",
                self._issue_row(connection, issue),
                step_id,
                step,
            )

    def code_steps(
        self, issue: IssueReference
    ) -> list[tuple[int | None, dict[str, object]]]:
        with self._reading() as connection:
            row = connection.execute(
                ISSUE_ID, (*self._names(issue.slug), issue.number)
            ).fetchone()
            return [] if row is None else code_steps.read(connection, int(row[0]))

    def plan(self, issue: IssueReference) -> str | None:
        with self._reading() as connection:
            row = connection.execute(
                f"SELECT issues.plan {ISSUE}", (*self._names(issue.slug), issue.number)
            ).fetchone()
        return None if row is None or row[0] is None else decode_plan(row[0])

    def save_plan(self, issue: IssueReference, plan: str) -> None:
        with self._writing() as connection:
            self._save(
                connection, issue, _SAVE_PLAN, (encode_plan(plan),), sqlite_base.now()
            )

    def set_parent(self, issue: IssueReference, parent: IssueReference) -> None:
        with self._writing() as connection:
            child = self._issue_row(connection, issue)
            above = self._issue_row(connection, parent)
            # The parent and every issue above it, which must not be the child.
            cycle = connection.execute(
                "WITH RECURSIVE up (id) AS (SELECT ? UNION "
                "SELECT issues.parent_id FROM issues JOIN up ON issues.id = up.id "
                "WHERE issues.parent_id IS NOT NULL) "
                "SELECT 1 FROM up WHERE id = ?",
                (above, child),
            ).fetchone()
            if cycle is not None:
                raise ValueError(
                    f"{issue.slug}#{issue.number} cannot be a sub-issue of "
                    f"{parent.slug}#{parent.number}, which is itself under it."
                )
            connection.execute(
                "UPDATE issues SET parent_id = ? WHERE id = ?", (above, child)
            )

    def forget(self, issue: IssueReference) -> None:
        """Clear the issue and its sub-issues, then delete their rows deepest
        first, but for those a lesson names and the parents of those."""
        with self._writing() as connection:
            row = connection.execute(
                ISSUE_ID, (*self._names(issue.slug), issue.number)
            ).fetchone()
            if row is None:
                return
            tree = connection.execute(
                "WITH RECURSIVE tree (id, depth) AS (SELECT ?, 0 UNION ALL "
                "SELECT issues.id, tree.depth + 1 FROM issues "
                "JOIN tree ON issues.parent_id = tree.id) "
                "SELECT id FROM tree ORDER BY depth DESC",
                (int(row[0]),),
            ).fetchall()
            connection.executemany(_FORGET, tree)
            # Deleted here, as a row kept for a lesson would keep them.
            connection.executemany("DELETE FROM code_steps WHERE issue_id = ?", tree)
            connection.executemany("DELETE FROM runs WHERE issue_id = ?", tree)
            connection.executemany("DELETE FROM pull_requests WHERE issue_id = ?", tree)
            connection.executemany(
                "DELETE FROM issues WHERE id = ? "
                "AND NOT EXISTS (SELECT 1 FROM lessons "
                "WHERE lessons.source_issue_id = issues.id) "
                "AND NOT EXISTS (SELECT 1 FROM issues AS child "
                "WHERE child.parent_id = issues.id)",
                tree,
            )

    def finished_at(self, issue: IssueReference) -> datetime | None:
        with self._reading() as connection:
            row = connection.execute(
                f"SELECT issues.finished_at {ISSUE}",
                (*self._names(issue.slug), issue.number),
            ).fetchone()
        if row is None or row[0] is None:
            return None
        return datetime.fromisoformat(row[0])


def drop_markers(connection: sqlite3.Connection, ids: Iterable[int]) -> None:
    """Delete the issues of `ids` that are now empty markers, and then their
    parents that are too, as `forget` keeps none that nothing names."""
    pending = set(ids)
    while pending:
        parents = set()
        for identifier in pending:
            row = connection.execute(
                "SELECT parent_id FROM issues WHERE id = ?", (identifier,)
            ).fetchone()
            deleted = connection.execute(
                "DELETE FROM issues WHERE id = ? AND status IS NULL AND plan IS NULL "
                "AND NOT EXISTS (SELECT 1 FROM lessons "
                "WHERE lessons.source_issue_id = issues.id) "
                "AND NOT EXISTS (SELECT 1 FROM issues AS child "
                "WHERE child.parent_id = issues.id)",
                (identifier,),
            ).rowcount
            if deleted and row is not None and row[0] is not None:
                parents.add(int(row[0]))
        pending = parents
