"""The SQLite store's issue rows: each issue's log, plan, parent, and when it
finished, and forgetting an issue with its sub-issues."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterable, Mapping
from datetime import datetime
from typing import Literal

from wonka.git import IssueReference
from wonka.plan.document import decode_plan, encode_plan
from wonka.store import runs, sqlite_base
from wonka.store.sqlite_base import BY_REPOSITORY, REPOSITORY, SQLiteBase
from wonka.workspace.log import FINISHED

# The texts kept per issue, each in its own column.
IssueText = Literal["log", "plan"]
ISSUE = f"FROM {BY_REPOSITORY['issues']} WHERE {REPOSITORY} AND issues.number = ?"
ISSUE_ID = f"SELECT issues.id {ISSUE}"
_READ_ISSUE: dict[IssueText, str] = {
    column: f"SELECT issues.{column} {ISSUE}" for column in ("log", "plan")
}
# A row without a log or plan is a marker, so the first text saved starts it.
_SAVE_ISSUE: dict[IssueText, str] = {
    column: (
        f"INSERT INTO issues (repository_id, number, {column}, created_at, "  # noqa: S608
        "updated_at) VALUES (?, ?, ?, ?, ?) "
        "ON CONFLICT (repository_id, number) DO UPDATE SET "
        f"{column} = excluded.{column}, "
        "created_at = CASE WHEN issues.log IS NULL AND issues.plan IS NULL "
        "THEN excluded.created_at ELSE issues.created_at END, "
        "updated_at = excluded.updated_at"
    )
    for column in ("log", "plan")
}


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

    def _issue_value(self, issue: IssueReference, column: IssueText) -> str | None:
        with self._reading() as connection:
            row = connection.execute(
                _READ_ISSUE[column], (*self._names(issue.slug), issue.number)
            ).fetchone()
        return None if row is None else row[0]

    def _save(
        self,
        connection: sqlite3.Connection,
        issue: IssueReference,
        column: IssueText,
        value: str,
        now: str,
        updated_at: str | None = None,
    ) -> None:
        """Save the issue's log or plan; it changed `now` unless `updated_at`
        says when."""
        repository = self._repository(connection, issue.slug)
        connection.execute(
            _SAVE_ISSUE[column],
            (repository, issue.number, value, now, updated_at or now),
        )

    def issues(self, slug: str | None = None) -> list[tuple[str, int]]:
        where, names = (
            ("repositories.host = ?", (self.host.hostname,))
            if slug is None
            else (REPOSITORY, self._names(slug))
        )
        with self._reading() as connection:
            rows = connection.execute(
                "SELECT repositories.owner || '/' || repositories.name, "  # noqa: S608
                f"issues.number FROM {BY_REPOSITORY['issues']} WHERE {where} "
                "AND (issues.log IS NOT NULL OR issues.plan IS NOT NULL) "
                "ORDER BY 1, issues.number",
                names,
            ).fetchall()
        return [(slug, int(number)) for slug, number in rows]

    def log(self, issue: IssueReference) -> dict[str, object] | None:
        """The log with its runs, which `runs` keeps, back in it."""
        with self._reading() as connection:
            row = connection.execute(
                f"SELECT issues.id, issues.log {ISSUE}",
                (*self._names(issue.slug), issue.number),
            ).fetchone()
            if row is None or row[1] is None:
                return None
            log = json.loads(row[1])
            if not isinstance(log, dict):
                raise ValueError(
                    f"The log of {issue.slug}#{issue.number} is no object."
                )
            runs.join(log, runs.read(connection, int(row[0])))
        return log

    def save_log(self, issue: IssueReference, log: Mapping[str, object]) -> None:
        """Save the log, its runs in `runs`, and when the issue finished: at
        the first save of a merged or closed status, until a later save has
        neither. The issue changed when the log's `updated_at` says."""
        finished = log.get("status") in FINISHED
        updated_at = log.get("updated_at")
        now = sqlite_base.now()
        fields, rows = runs.split(f"{issue.slug}#{issue.number}", log)
        with self._writing() as connection:
            self._save(
                connection,
                issue,
                "log",
                json.dumps(fields),
                now,
                updated_at if isinstance(updated_at, str) else None,
            )
            runs.save(connection, self._issue_row(connection, issue), rows)
            connection.execute(
                "UPDATE issues SET finished_at = CASE WHEN ? "  # noqa: S608
                "THEN COALESCE(finished_at, ?) ELSE NULL END "
                f"WHERE id = ({ISSUE_ID})",
                (finished, now, *self._names(issue.slug), issue.number),
            )

    def plan(self, issue: IssueReference) -> str | None:
        document = self._issue_value(issue, "plan")
        return None if document is None else decode_plan(document)

    def save_plan(self, issue: IssueReference, plan: str) -> None:
        with self._writing() as connection:
            self._save(connection, issue, "plan", encode_plan(plan), sqlite_base.now())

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
            connection.executemany(
                "UPDATE issues SET log = NULL, plan = NULL WHERE id = ?", tree
            )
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
                "DELETE FROM issues WHERE id = ? AND log IS NULL AND plan IS NULL "
                "AND NOT EXISTS (SELECT 1 FROM lessons "
                "WHERE lessons.source_issue_id = issues.id) "
                "AND NOT EXISTS (SELECT 1 FROM issues AS child "
                "WHERE child.parent_id = issues.id)",
                (identifier,),
            ).rowcount
            if deleted and row is not None and row[0] is not None:
                parents.add(int(row[0]))
        pending = parents
