"""The store kept in one SQLite database in the workspace.

`SQLiteStore` joins the classes that each serve one concern: `sqlite_base`
holds the connections, transactions, and schema upgrades, `sqlite_issues`
the issue rows, `sqlite_lessons` the lessons, and `sqlite_locks` the issue
holds. This module serves the rest: summaries, pull requests, baselines,
usage, history, outages, messages, and the times of the last pass and
clean-up.

These modules, `code_steps`, `history_rows`, `issue_columns`,
`event_rows`, `lesson_rows`, `message_rows`, `outage_rows`, `pull_requests`,
`runs`, `summaries`, `usage_rows`, `waiting_rows`, `schema`, and the
revisions in `migrations/` are the only modules that import `sqlite3` or
hold SQL. The schema stays portable to Postgres: each field of a log is a
column of `issues`, as `issue_columns` says, a log's runs are rows of `runs`
and the processes that ran its code rows of `code_steps`, a plan is JSON
text as `wonka.plan.document` encodes it, times are ISO 8601 UTC text, ids
are plain integer keys, and conflicts use `ON CONFLICT`, never `INSERT OR`.
Every value is bound with the type its column declares, so nothing relies
on SQLite's type affinity. Holding an issue keeps a `flock` on a file beside
the database, which the kernel releases when the holder dies.

A repository is named by its host, owner, and name. The host is the store's
own, the one GitHub host Wonka is configured with, so callers name
repositories by slug as everywhere else.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from datetime import date, datetime

from wonka.git import IssueReference
from wonka.store import (
    event_rows,
    history_rows,
    message_rows,
    outage_rows,
    pull_requests,
    sqlite_base,
    summaries,
    usage_rows,
    waiting_rows,
)
from wonka.store.sqlite_base import BY_REPOSITORY, DATABASE, REPOSITORY, split
from wonka.store.sqlite_issues import ISSUE_ID
from wonka.store.sqlite_lessons import SQLiteLessons
from wonka.store.sqlite_locks import SQLiteLocks
from wonka.store.store import (
    EVERY_ISSUE,
    HistoryKey,
    HistoryRow,
    MergedRow,
    Outage,
    PullRequestCondition,
    RecordedPullRequest,
    RepositoryCounts,
    SummaryFilter,
    SummaryPage,
    SummarySort,
    UsageGroup,
    UsageRow,
    UsageTotal,
    WaitingIssue,
)

__all__ = ["DATABASE", "SQLiteStore"]


class SQLiteStore(SQLiteLessons, SQLiteLocks):
    """The store in the SQLite database at `path`, with lock files beside it."""

    def summaries(
        self,
        where: SummaryFilter = EVERY_ISSUE,
        sort: SummarySort = "updated",
        descending: bool = True,
        cursor: str | None = None,
        limit: int = 50,
    ) -> SummaryPage:
        names = None if where.repository is None else split(where.repository)
        with self._reading() as connection:
            return summaries.page(
                connection,
                self.host.hostname,
                names,
                where,
                sort,
                descending,
                cursor,
                limit,
            )

    def count_summaries(
        self,
        counts: Mapping[str, SummaryFilter],
        where: SummaryFilter = EVERY_ISSUE,
    ) -> list[RepositoryCounts]:
        names = None if where.repository is None else split(where.repository)
        with self._reading() as connection:
            return summaries.counts(
                connection, self.host.hostname, names, counts, where
            )

    def waiting_issues(self) -> list[WaitingIssue]:
        with self._reading() as connection:
            return waiting_rows.read(connection, self.host.hostname)

    def pull_request_condition(
        self, issue: IssueReference
    ) -> PullRequestCondition | None:
        with self._reading() as connection:
            row = connection.execute(
                ISSUE_ID, (*self._names(issue.slug), issue.number)
            ).fetchone()
            return None if row is None else pull_requests.read(connection, row[0])

    def learn_pull_request(
        self,
        issue: IssueReference,
        number: int | None,
        change: Callable[[PullRequestCondition], PullRequestCondition],
    ) -> PullRequestCondition | None:
        with self._writing() as connection:
            row = connection.execute(
                ISSUE_ID, (*self._names(issue.slug), issue.number)
            ).fetchone()
            if row is None:
                return None
            name = f"{issue.slug}#{issue.number}"
            return pull_requests.learn(
                connection, name, int(row[0]), number, change, sqlite_base.now()
            )

    def unfinished_pull_requests(self) -> list[RecordedPullRequest]:
        with self._reading() as connection:
            rows = connection.execute(
                pull_requests.UNFINISHED, (self.host.hostname,)
            ).fetchall()
        # A log that names no repository changes the issue's own.
        return [
            RecordedPullRequest(
                IssueReference(owner, name, number, self.host),
                slug or f"{owner}/{name}",
                pull_request,
            )
            for owner, name, number, slug, pull_request in rows
        ]

    def baseline(self, slug: str) -> str | None:
        with self._reading() as connection:
            row = connection.execute(
                f"SELECT baselines.tree FROM {BY_REPOSITORY['baselines']} "  # noqa: S608
                f"WHERE {REPOSITORY}",
                self._names(slug),
            ).fetchone()
        return None if row is None else row[0]

    def save_baseline(self, slug: str, tree: str) -> None:
        with self._writing() as connection:
            repository = self._repository(connection, slug)
            connection.execute(
                "INSERT INTO baselines (repository_id, tree, updated_at) "
                "VALUES (?, ?, ?) ON CONFLICT (repository_id) DO UPDATE "
                "SET tree = excluded.tree, updated_at = excluded.updated_at",
                (repository, tree, sqlite_base.now()),
            )

    def save_usage(
        self, issue: IssueReference, slug: str, rows: Sequence[UsageRow]
    ) -> None:
        if not rows:
            return
        with self._writing() as connection:
            origin = self._repository(connection, issue.slug)
            repository = self._repository(connection, slug)
            usage_rows.save(connection, (origin, issue.number), repository, rows)

    def daily_tokens(self, slug: str, day: date) -> int:
        with self._reading() as connection:
            return usage_rows.day_tokens(connection, self._names(slug), day)

    def usage(self, first: date, group: UsageGroup) -> list[UsageTotal]:
        with self._reading() as connection:
            return usage_rows.totals(connection, self.host.hostname, first, group)

    def add_history(self, rows: Sequence[HistoryRow]) -> None:
        history_rows.check(rows)
        recorded = sqlite_base.now()
        with self._writing() as connection:
            for row in rows:
                repository = self._repository(connection, row.slug)
                connection.execute(
                    history_rows.ADD,
                    (repository, *history_rows.values(row), recorded),
                )

    def history(self, slug: str) -> list[HistoryRow]:
        with self._reading() as connection:
            return history_rows.repository(connection, slug, self._names(slug))

    def project_history(
        self, slug: str, key: HistoryKey, limit: int
    ) -> list[MergedRow]:
        with self._reading() as connection:
            return history_rows.merged(
                connection, history_rows.PROJECT, self._names(slug), key, limit
            )

    def owner_history(self, owner: str, key: HistoryKey, limit: int) -> list[MergedRow]:
        names = (self.host.hostname, owner)
        with self._reading() as connection:
            return history_rows.merged(
                connection, history_rows.OWNER, names, key, limit
            )

    def outages(self) -> list[Outage]:
        with self._reading() as connection:
            return outage_rows.read(connection)

    def record_outage(self, outage: Outage) -> None:
        with self._writing() as connection:
            outage_rows.record(connection, outage)

    def end_outage(self, model: str) -> None:
        with self._writing() as connection:
            outage_rows.end(connection, model)

    def record_messages(self, subject: str, texts: Sequence[str]) -> set[str]:
        with self._writing() as connection:
            return message_rows.record(connection, subject, texts)

    def record_pass(self, finished_at: datetime) -> None:
        with self._writing() as connection:
            event_rows.record(connection, event_rows.PASS, finished_at)

    def last_pass(self) -> str | None:
        with self._reading() as connection:
            return event_rows.last(connection, event_rows.PASS)

    def record_clean(self, started_at: datetime) -> None:
        with self._writing() as connection:
            event_rows.record(connection, event_rows.CLEAN, started_at)

    def last_clean(self) -> str | None:
        with self._reading() as connection:
            return event_rows.last(connection, event_rows.CLEAN)
