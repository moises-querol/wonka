"""The store kept in one SQLite database in the workspace.

It, `history_rows`, `operations`, `pull_requests`, `runs`, `summaries`,
`schema`, and the revisions in `migrations/` are the only modules that
import `sqlite3` or hold SQL. The schema stays portable to Postgres: a log
and a plan are JSON text, the plan as `wonka.plan.document` encodes it, a
log's runs are rows of `runs`, times are ISO 8601 UTC text, ids are plain
integer keys, and conflicts use `ON CONFLICT`, never `INSERT OR`. Every
value is bound with the type its column declares, so nothing relies on
SQLite's type affinity. Holding an issue keeps a `flock` on a file beside
the database, which the kernel releases when the holder dies.

A repository is named by its host, owner, and name. The host is the store's
own, the one GitHub host Wonka is configured with, so callers name
repositories by slug as everywhere else.
"""

from __future__ import annotations

import json
import os
import sqlite3
import threading
from collections import Counter
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from contextlib import AbstractContextManager, closing, contextmanager
from dataclasses import replace
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Literal, cast

from wonka.git import GITHUB_COM, GitHubHost, IssueReference
from wonka.plan.document import decode_plan, encode_plan
from wonka.redact import redact
from wonka.store import (
    history_rows,
    operations,
    pull_requests,
    runs,
    schema,
    summaries,
)
from wonka.store.flock import held_locks, holding, is_held, schema_shared
from wonka.store.store import (
    EVERY_ISSUE,
    HistoryRow,
    Lesson,
    LessonOrigin,
    Outage,
    PullRequestCondition,
    RepositoryCounts,
    RunUsage,
    Store,
    SummaryFilter,
    SummaryPage,
    SummarySort,
)
from wonka.workspace.log import FINISHED, LessonKind

# The database a workspace's store keeps, at the root of the workspace.
DATABASE = "wonka.db"
# The texts kept per issue, each in its own column.
IssueText = Literal["log", "plan"]
_REPOSITORY = (
    "repositories.host = ? AND repositories.owner = ? AND repositories.name = ?"
)
# Each table of per-repository rows joined to its repository, so a query
# picks a repository's rows with `_REPOSITORY`.
_BY_REPOSITORY = {
    table: f"{table} JOIN repositories ON repositories.id = {table}.repository_id"
    for table in ("issues", "lessons", "baselines", "budgets")
}
_ISSUE = f"FROM {_BY_REPOSITORY['issues']} WHERE {_REPOSITORY} AND issues.number = ?"
_ISSUE_ID = f"SELECT issues.id {_ISSUE}"
_LAST_STEP = f"SELECT json_extract(issues.log, '$.last_step') {_ISSUE}"
_READ_ISSUE: dict[IssueText, str] = {
    column: f"SELECT issues.{column} {_ISSUE}" for column in ("log", "plan")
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
_LESSONS = (
    "SELECT lessons.id, lessons.lesson, lessons.origin, sources.owner, "  # noqa: S608
    "sources.name, source.number, lessons.source_url "
    f"FROM {_BY_REPOSITORY['lessons']} "
    "LEFT JOIN issues AS source ON source.id = lessons.source_issue_id "
    "LEFT JOIN repositories AS sources ON sources.id = source.repository_id "
    f"WHERE {_REPOSITORY} AND lessons.kind = ? AND lessons.status = ? "
)
_ACTIVE_LESSONS = _LESSONS + "ORDER BY lessons.position, lessons.id"
# Archived lessons in the order they were archived, which sets `updated_at`.
_ARCHIVED_LESSONS = (
    _LESSONS + "ORDER BY lessons.updated_at, lessons.position, lessons.id"
)
_INSERT_LESSON = (
    "INSERT INTO lessons (repository_id, kind, status, origin, position, lesson, "
    "source_issue_id, source_url, created_at, updated_at) "
    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"
)
# The status of the lessons a read or an append is about.
LessonStatus = Literal["active", "archived"]
# How many issues this process holds per locks folder, so a store never
# upgrades the schema under a hold of its own process, which would wait on it.
_holds: Counter[Path] = Counter()
_holds_guard = threading.Lock()


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def _utc(moment: datetime) -> str:
    """A time as the store writes them, to compare with the ones it holds."""
    return moment.astimezone(UTC).isoformat(timespec="seconds")


def _split(slug: str) -> tuple[str, str]:
    owner, _, name = slug.partition("/")
    if not owner or not name or "/" in name:
        raise ValueError(f"Not a repository: {slug}. Expected <owner>/<repository>.")
    return owner, name


class SQLiteStore(Store):
    """The store in the SQLite database at `path`, with lock files beside it.

    Each thread keeps one connection of its own, opened at its first
    transaction and opened again after a fork or a failed transaction, so the
    store can be shared by threads and survives a fork. The database runs in
    WAL mode, so readers never wait for a writer. Its schema is upgraded once,
    when the store first opens it, and every transaction checks its version
    first.
    """

    def __init__(self, path: Path, host: GitHubHost = GITHUB_COM) -> None:
        self.path = path
        self.host = host
        # Issue holds are the workspace's, whatever the database; schema
        # locks are the database's, so a branch's copy upgrades without
        # waiting for the holds on the live one.
        self._locks = path.parent / "locks"
        self._schema_locks = (
            self._locks if path.name == DATABASE else self._locks / path.name
        )
        self._migrated = False
        self._migrating = threading.Lock()
        self._local = threading.local()

    def __getstate__(self) -> dict[str, object]:
        """What a process sending the store to another one sends: no lock and
        no connection."""
        return {"path": self.path, "host": self.host}

    def __setstate__(self, state: dict[str, object]) -> None:
        self.__init__(cast(Path, state["path"]), cast(GitHubHost, state["host"]))

    def exists(self) -> bool:
        return self.path.exists()

    def backup_path(self, revision: str) -> Path:
        """Where an upgrade copies the database from schema `revision` first."""
        return schema.backup_path(self.path, revision)

    def upgrade(self, revision: str = "head") -> None:
        """Upgrade the schema to `revision`, as `wonka db upgrade` does."""
        with self._migrating:
            schema.migrate(self.path, self._schema_locks, self._holding_any, revision)

    def downgrade(self, revision: str) -> Path:
        """Downgrade the schema to `revision`; return the copy made first."""
        with self._migrating:
            return schema.downgrade(
                self.path, self._schema_locks, revision, self._holding_any
            )

    def _ready(self) -> None:
        """Upgrade the schema the first time this store opens the database."""
        with self._migrating:
            if not self._migrated:
                schema.migrate(self.path, self._schema_locks, self._holding_any)
                self._migrated = True

    def _holding_any(self) -> bool:
        with _holds_guard:
            return _holds[self._schema_locks.resolve()] > 0

    def _connection(self) -> sqlite3.Connection:
        """This thread's connection, opened at its first use in this process."""
        local = self._local
        # A connection inherited through a fork is the parent's, never used.
        if getattr(local, "pid", None) != os.getpid():
            local.connection = None
            local.pid = os.getpid()
        connection: sqlite3.Connection | None = local.connection
        if connection is None:
            connection = local.connection = schema.connect(self.path)
        return connection

    @contextmanager
    def _transaction(self, begin: str) -> Iterator[sqlite3.Connection]:
        """One transaction that checks the schema's version before anything.

        A transaction that fails closes its connection, so the next one opens
        a fresh one whatever state the failure left.
        """
        self._ready()
        connection = self._connection()
        try:
            connection.execute(begin)
            try:
                schema.check_version(connection, self.path)
                yield connection
            except BaseException:
                connection.execute("ROLLBACK")
                raise
            connection.execute("COMMIT")
        except BaseException:
            self._local.connection = None
            connection.close()
            raise

    def _reading(self) -> AbstractContextManager[sqlite3.Connection]:
        """One transaction whose reads all see one state of the database."""
        return self._transaction("BEGIN")

    def _writing(self) -> AbstractContextManager[sqlite3.Connection]:
        """One transaction that takes the write lock before its first read."""
        return self._transaction("BEGIN IMMEDIATE")

    def _names(self, slug: str) -> tuple[str, str, str]:
        """The host, owner, and name a repository's row is keyed by."""
        return (self.host.hostname, *_split(slug))

    def _repository(self, connection: sqlite3.Connection, slug: str) -> int:
        """The id of a repository, adding it the first time it is named."""
        names = self._names(slug)
        connection.execute(
            "INSERT INTO repositories (host, owner, name) VALUES (?, ?, ?) "
            "ON CONFLICT (host, owner, name) DO NOTHING",
            names,
        )
        row = connection.execute(
            f"SELECT id FROM repositories WHERE {_REPOSITORY}",  # noqa: S608
            names,
        ).fetchone()
        return int(row[0])

    def _issue_row(self, connection: sqlite3.Connection, issue: IssueReference) -> int:
        """The id of an issue's row, adding an empty one when there is none."""
        repository = self._repository(connection, issue.slug)
        now = _now()
        connection.execute(
            "INSERT INTO issues (repository_id, number, created_at, updated_at) "
            "VALUES (?, ?, ?, ?) ON CONFLICT (repository_id, number) DO NOTHING",
            (repository, issue.number, now, now),
        )
        row = connection.execute(
            _ISSUE_ID, (*self._names(issue.slug), issue.number)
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
            else (_REPOSITORY, self._names(slug))
        )
        with self._reading() as connection:
            rows = connection.execute(
                "SELECT repositories.owner || '/' || repositories.name, "  # noqa: S608
                f"issues.number FROM {_BY_REPOSITORY['issues']} WHERE {where} "
                "AND (issues.log IS NOT NULL OR issues.plan IS NOT NULL) "
                "ORDER BY 1, issues.number",
                names,
            ).fetchall()
        return [(slug, int(number)) for slug, number in rows]

    def log(self, issue: IssueReference) -> dict[str, object] | None:
        """The log with its runs, which `runs` keeps, back in it."""
        with self._reading() as connection:
            row = connection.execute(
                f"SELECT issues.id, issues.log {_ISSUE}",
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
        now = _now()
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
                f"WHERE id = ({_ISSUE_ID})",
                (finished, now, *self._names(issue.slug), issue.number),
            )

    def summaries(
        self,
        where: SummaryFilter = EVERY_ISSUE,
        sort: SummarySort = "updated",
        descending: bool = True,
        cursor: str | None = None,
        limit: int = 50,
    ) -> SummaryPage:
        names = None if where.repository is None else _split(where.repository)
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
        names = None if where.repository is None else _split(where.repository)
        with self._reading() as connection:
            return summaries.counts(
                connection, self.host.hostname, names, counts, where
            )

    def plan(self, issue: IssueReference) -> str | None:
        document = self._issue_value(issue, "plan")
        return None if document is None else decode_plan(document)

    def save_plan(self, issue: IssueReference, plan: str) -> None:
        with self._writing() as connection:
            self._save(connection, issue, "plan", encode_plan(plan), _now())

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
                _ISSUE_ID, (*self._names(issue.slug), issue.number)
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

    def pull_request_condition(
        self, issue: IssueReference
    ) -> PullRequestCondition | None:
        with self._reading() as connection:
            row = connection.execute(
                _ISSUE_ID, (*self._names(issue.slug), issue.number)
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
                _ISSUE_ID, (*self._names(issue.slug), issue.number)
            ).fetchone()
            if row is None:
                return None
            name = f"{issue.slug}#{issue.number}"
            return pull_requests.learn(
                connection, name, int(row[0]), number, change, _now()
            )

    def finished_at(self, issue: IssueReference) -> datetime | None:
        with self._reading() as connection:
            row = connection.execute(
                f"SELECT issues.finished_at {_ISSUE}",
                (*self._names(issue.slug), issue.number),
            ).fetchone()
        if row is None or row[0] is None:
            return None
        return datetime.fromisoformat(row[0])

    def _lock_file(self, issue: IssueReference) -> Path:
        return self._locks / issue.owner / issue.repository / f"{issue.number}.lock"

    @contextmanager
    def _hold(self, issue: IssueReference) -> Iterator[None]:
        # Upgrade first: once this process holds an issue, it cannot.
        self._ready()
        key = self._schema_locks.resolve()
        with schema_shared(self._schema_locks), holding(self._lock_file(issue)):
            with _holds_guard:
                _holds[key] += 1
            try:
                yield
            finally:
                with _holds_guard:
                    _holds[key] -= 1

    def hold(self, issue: IssueReference) -> AbstractContextManager[None]:
        return self._hold(issue)

    def held(self, issue: IssueReference) -> bool:
        return is_held(self._lock_file(issue))

    def held_issues(self) -> list[IssueReference]:
        return [IssueReference(*key, self.host) for key in held_locks(self._locks)]

    def last_step(self, issue: IssueReference) -> dict[str, object] | None:
        with self._reading() as connection:
            row = connection.execute(
                _LAST_STEP, (*self._names(issue.slug), issue.number)
            ).fetchone()
        step = None if row is None or row[0] is None else json.loads(row[0])
        return step if isinstance(step, dict) else None

    def _lesson(self, row: Sequence[object]) -> Lesson:
        _, text, origin, owner, name, number, url = row
        source = (
            None
            if number is None
            else IssueReference(str(owner), str(name), cast(int, number), self.host)
        )
        return Lesson(
            str(text), cast(LessonOrigin, origin), source, cast(str | None, url)
        )

    def _read_lessons(
        self,
        connection: sqlite3.Connection,
        slug: str,
        kind: LessonKind,
        status: LessonStatus = "active",
    ) -> list[tuple[int, Lesson]]:
        query = _ACTIVE_LESSONS if status == "active" else _ARCHIVED_LESSONS
        rows = connection.execute(query, (*self._names(slug), kind, status)).fetchall()
        return [(int(row[0]), self._lesson(row)) for row in rows]

    def lessons(self, slug: str, kind: LessonKind) -> list[Lesson]:
        with self._reading() as connection:
            return [lesson for _, lesson in self._read_lessons(connection, slug, kind)]

    def archived_lessons(self, slug: str, kind: LessonKind) -> list[Lesson]:
        with self._reading() as connection:
            rows = self._read_lessons(connection, slug, kind, "archived")
        return [lesson for _, lesson in rows]

    def _insert_lesson(
        self,
        connection: sqlite3.Connection,
        repository: int,
        kind: LessonKind,
        position: int,
        lesson: Lesson,
        status: LessonStatus = "active",
    ) -> None:
        if (lesson.origin == "learned") != (lesson.source is not None):
            should = "must" if lesson.origin == "learned" else "must not"
            raise ValueError(
                f"The {lesson.origin} lesson {lesson.text!r} {should} name the "
                "issue it was learned on."
            )
        source = (
            None
            if lesson.source is None
            else self._issue_row(connection, lesson.source)
        )
        now = _now()
        connection.execute(
            _INSERT_LESSON,
            (
                repository,
                kind,
                status,
                lesson.origin,
                position,
                lesson.text,
                source,
                lesson.source_url,
                now,
                now,
            ),
        )

    def _append_lessons(
        self,
        slug: str,
        kind: LessonKind,
        choose: Callable[[list[Lesson]], Sequence[Lesson]],
        status: LessonStatus,
    ) -> list[Lesson]:
        """Append the lessons `choose` picks given those of `status`, with it."""
        with self._writing() as connection:
            existing = self._read_lessons(connection, slug, kind, status)
            added = list(choose([lesson for _, lesson in existing]))
            if not added:
                return []
            repository = self._repository(connection, slug)
            (last,) = connection.execute(
                "SELECT COALESCE(MAX(position), 0) FROM lessons "
                "WHERE repository_id = ? AND kind = ?",
                (repository, kind),
            ).fetchone()
            for offset, lesson in enumerate(added, start=1):
                self._insert_lesson(
                    connection, repository, kind, int(last) + offset, lesson, status
                )
        return added

    def add_lessons(
        self,
        slug: str,
        kind: LessonKind,
        choose: Callable[[list[Lesson]], Sequence[Lesson]],
    ) -> list[Lesson]:
        return self._append_lessons(slug, kind, choose, "active")

    def add_archived_lessons(
        self,
        slug: str,
        kind: LessonKind,
        choose: Callable[[list[Lesson]], Sequence[Lesson]],
    ) -> list[Lesson]:
        return self._append_lessons(slug, kind, choose, "archived")

    def compile_lessons(
        self,
        slug: str,
        kind: LessonKind,
        seen: Sequence[Lesson],
        replaced: Sequence[Lesson],
        compiled: Sequence[str],
    ) -> bool:
        with self._writing() as connection:
            existing = self._read_lessons(connection, slug, kind)
            if [lesson for _, lesson in existing] != list(seen):
                return False
            repository = self._repository(connection, slug)
            gone = set(replaced)
            archived_at = _now()
            order: list[int | str] = []
            for identifier, lesson in existing:
                if lesson not in gone:
                    order.append(identifier)
                    continue
                connection.execute(
                    "UPDATE lessons SET status = 'archived', updated_at = ? "
                    "WHERE id = ?",
                    (archived_at, identifier),
                )
                if not any(isinstance(item, str) for item in order):
                    # The compiled lessons take the place of the oldest one.
                    order.extend(compiled)
            for position, item in enumerate(order, start=1):
                if isinstance(item, str):
                    self._insert_lesson(
                        connection, repository, kind, position, Lesson(item, "compiled")
                    )
                else:
                    connection.execute(
                        "UPDATE lessons SET position = ? WHERE id = ?",
                        (position, item),
                    )
        return True

    def lesson_repositories(self) -> list[str]:
        with self._reading() as connection:
            rows = connection.execute(
                "SELECT DISTINCT repositories.owner || '/' || repositories.name "
                "FROM lessons JOIN repositories "
                "ON repositories.id = lessons.repository_id "
                "WHERE repositories.host = ? ORDER BY 1",
                (self.host.hostname,),
            ).fetchall()
        return [str(row[0]) for row in rows]

    def _delete_lessons(
        self, connection: sqlite3.Connection, where: str, *values: object
    ) -> int:
        """Delete the lessons `where` picks, then the issues they alone kept."""
        rows = connection.execute(
            "SELECT lessons.id, lessons.source_issue_id FROM lessons "  # noqa: S608
            "JOIN repositories ON repositories.id = lessons.repository_id "
            f"WHERE repositories.host = ? AND {where}",
            (self.host.hostname, *values),
        ).fetchall()
        connection.executemany(
            "DELETE FROM lessons WHERE id = ?", [(row[0],) for row in rows]
        )
        _drop_markers(connection, {int(row[1]) for row in rows if row[1] is not None})
        return len(rows)

    def forget_lessons(self, slug: str) -> int:
        owner, name = _split(slug)
        with self._writing() as connection:
            return self._delete_lessons(
                connection,
                "repositories.owner = ? AND repositories.name = ?",
                owner,
                name,
            )

    def forget_archived_lessons(self, before: datetime) -> int:
        with self._writing() as connection:
            return self._delete_lessons(
                connection,
                "lessons.status = 'archived' AND lessons.updated_at < ?",
                _utc(before),
            )

    def baseline(self, slug: str) -> str | None:
        with self._reading() as connection:
            row = connection.execute(
                f"SELECT baselines.tree FROM {_BY_REPOSITORY['baselines']} "  # noqa: S608
                f"WHERE {_REPOSITORY}",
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
                (repository, tree, _now()),
            )

    def daily_tokens(self, slug: str, day: date) -> int:
        with self._reading() as connection:
            return operations.day_tokens(connection, self._names(slug), day)

    def daily_spend(self, day: date) -> dict[str, int]:
        with self._reading() as connection:
            return operations.spend(connection, self.host.hostname, day)

    def runs_since(self, day: date) -> list[RunUsage]:
        with self._reading() as connection:
            return operations.runs_since(connection, self.host.hostname, day)

    def add_daily_tokens(self, slug: str, day: date, tokens: int) -> None:
        if tokens < 0:
            raise ValueError(
                f"Cannot add {tokens} tokens to the budget of {slug} on "
                f"{day.isoformat()}: the tokens spent are never negative."
            )
        with self._writing() as connection:
            repository = self._repository(connection, slug)
            connection.execute(
                operations.ADD_TOKENS, (repository, day.isoformat(), tokens)
            )

    def add_history(self, rows: Sequence[HistoryRow]) -> None:
        history_rows.check(rows)
        recorded = _now()
        with self._writing() as connection:
            for row in rows:
                repository = self._repository(connection, row.slug)
                connection.execute(
                    history_rows.ADD,
                    (repository, *history_rows.values(row), recorded),
                )

    def history(self, owner: str) -> list[HistoryRow]:
        with self._reading() as connection:
            rows = connection.execute(
                history_rows.READ, (self.host.hostname, owner)
            ).fetchall()
        return [history_rows.read_row(row) for row in rows]

    def outages(self) -> list[Outage]:
        with self._reading() as connection:
            return operations.outages(connection)

    def record_outage(self, outage: Outage) -> None:
        detail = None if outage.detail is None else redact(outage.detail)
        with self._writing() as connection:
            operations.record_outage(connection, replace(outage, detail=detail))

    def end_outage(self, model: str) -> None:
        with self._writing() as connection:
            connection.execute("DELETE FROM outages WHERE model = ?", (model,))

    def forget_backups(self, before: datetime | None = None) -> list[str]:
        return schema.forget_backups(self.path, before)

    def optimize(self) -> None:
        # Refreshes the planner's statistics of the tables that changed most.
        if not self.path.exists():
            return
        self._ready()
        try:
            with closing(schema.connect(self.path)) as connection:
                connection.execute("PRAGMA optimize")
        except sqlite3.Error as error:
            raise ValueError(f"{self.path}: PRAGMA optimize failed: {error}") from error


def _drop_markers(connection: sqlite3.Connection, ids: Iterable[int]) -> None:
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
