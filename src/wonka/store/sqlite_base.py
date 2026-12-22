"""The base of the SQLite store: its database file, per-thread connections,
transactions, schema upgrades, and the repository rows every concern keys by.

The classes of `sqlite_issues`, `sqlite_lessons`, and `sqlite_locks` build on
it, and `sqlite.SQLiteStore` joins them.
"""

from __future__ import annotations

import os
import sqlite3
import threading
from collections import Counter
from collections.abc import Iterator
from contextlib import AbstractContextManager, closing, contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import cast

from wonka.git import GITHUB_COM, GitHubHost
from wonka.store import schema
from wonka.store.store import Store

# The database a workspace's store keeps at its root, unless set elsewhere.
DATABASE = "wonka.db"
# The folder of lock files: the workspace's holds the issue holds, and the
# database's the schema locks.
LOCKS = "locks"
REPOSITORY = (
    "repositories.host = ? AND repositories.owner = ? AND repositories.name = ?"
)
# Each table of per-repository rows joined to its repository, so a query
# picks a repository's rows with `REPOSITORY`.
BY_REPOSITORY = {
    table: f"{table} JOIN repositories ON repositories.id = {table}.repository_id"
    for table in ("issues", "lessons", "baselines")
}
# How many issues this process holds per locks folder, so a store never
# upgrades the schema under a hold of its own process, which would wait on it.
_holds: Counter[Path] = Counter()
_holds_guard = threading.Lock()


def now() -> str:
    """The time a row records as changed, as ISO 8601 UTC text."""
    return datetime.now(UTC).isoformat(timespec="seconds")


def split(slug: str) -> tuple[str, str]:
    """The owner and name of `<owner>/<repository>`."""
    owner, _, name = slug.partition("/")
    if not owner or not name or "/" in name:
        raise ValueError(f"Not a repository: {slug}. Expected <owner>/<repository>.")
    return owner, name


class SQLiteBase(Store):
    """The SQLite database at `path`, with the issue holds in `locks`.

    `locks` is the workspace's locks folder, beside the database when not
    given; the schema locks always sit beside the database.

    Each thread keeps one connection of its own, opened at its first
    transaction and opened again after a fork or a failed transaction, so the
    store can be shared by threads and survives a fork. The database runs in
    WAL mode, so readers never wait for a writer. Its schema is upgraded once,
    when the store first opens it, and every transaction checks its version
    first.
    """

    def __init__(
        self, path: Path, host: GitHubHost = GITHUB_COM, locks: Path | None = None
    ) -> None:
        self.path = path
        self.host = host
        beside = path.parent / LOCKS
        # Issue holds are the workspace's, whatever the database; schema
        # locks are the database's, so a branch's copy upgrades without
        # waiting for the holds on the live one.
        self._locks = beside if locks is None else locks
        self._schema_locks = beside if path.name == DATABASE else beside / path.name
        self._migrated = False
        self._migrating = threading.Lock()
        self._local = threading.local()

    def __getstate__(self) -> dict[str, object]:
        """What a process sending the store to another one sends: no lock and
        no connection."""
        return {"path": self.path, "host": self.host, "locks": self._locks}

    def __setstate__(self, state: dict[str, object]) -> None:
        self.__init__(
            cast(Path, state["path"]),
            cast(GitHubHost, state["host"]),
            cast(Path, state["locks"]),
        )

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

    @contextmanager
    def _counting_hold(self) -> Iterator[None]:
        """Count a hold of this process while it lasts, for `_holding_any`."""
        key = self._schema_locks.resolve()
        with _holds_guard:
            _holds[key] += 1
        try:
            yield
        finally:
            with _holds_guard:
                _holds[key] -= 1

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
        return (self.host.hostname, *split(slug))

    def _repository(self, connection: sqlite3.Connection, slug: str) -> int:
        """The id of a repository, adding it the first time it is named."""
        names = self._names(slug)
        connection.execute(
            "INSERT INTO repositories (host, owner, name) VALUES (?, ?, ?) "
            "ON CONFLICT (host, owner, name) DO NOTHING",
            names,
        )
        row = connection.execute(
            f"SELECT id FROM repositories WHERE {REPOSITORY}",  # noqa: S608
            names,
        ).fetchone()
        return int(row[0])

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
