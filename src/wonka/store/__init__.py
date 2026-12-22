"""Wonka's state behind one `Store` interface.

`open_store` is the only place that names an implementation, so moving the
state to another database changes this module and the store's own; SQLite is
the only implementation so far. `substitute` puts another store in its place
for a workspace while a block runs, such as a test double.

The database file may sit outside the workspace; the issue holds stay in the
workspace's `locks` folder either way.
"""

from __future__ import annotations

import threading
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from wonka.git import GITHUB_COM, GitHubHost
from wonka.store import branch
from wonka.store.sqlite import DATABASE, SQLiteStore
from wonka.store.sqlite_base import LOCKS
from wonka.store.store import (
    Checks,
    HistoryKey,
    HistoryRow,
    IssueHeldError,
    IssueSummary,
    Lesson,
    LessonOrigin,
    Mergeable,
    MergedRow,
    Outage,
    OutageReason,
    Outcome,
    PullRequestCondition,
    RecordedPullRequest,
    RepositoryCounts,
    Review,
    RunSummary,
    SchemaChangedError,
    Store,
    SummaryFilter,
    SummaryPage,
    SummarySort,
    UsageGroup,
    UsageRow,
    UsageTotal,
    WaitingIssue,
)

__all__ = [
    "DATABASE",
    "Checks",
    "DatabaseMovedError",
    "HistoryKey",
    "HistoryRow",
    "IssueHeldError",
    "IssueSummary",
    "Lesson",
    "LessonOrigin",
    "Mergeable",
    "MergedRow",
    "Outage",
    "OutageReason",
    "Outcome",
    "PullRequestCondition",
    "RecordedPullRequest",
    "RepositoryCounts",
    "Review",
    "RunSummary",
    "SchemaChangedError",
    "Store",
    "SummaryFilter",
    "SummaryPage",
    "SummarySort",
    "UsageGroup",
    "UsageRow",
    "UsageTotal",
    "WaitingIssue",
    "check_not_moved",
    "open_store",
    "substitute",
]

# One store per workspace, database, and host, so every caller shares its
# schema upgrade.
_stores: dict[tuple[Path, Path, GitHubHost], Store] = {}
# The stores that take the place of a workspace's, whatever the host.
_substitutes: dict[Path, Store] = {}
_guard = threading.Lock()


class DatabaseMovedError(ValueError):
    """The configured database is missing, but the workspace holds one."""


def check_not_moved(workspace: Path, database: Path) -> None:
    """Refuse to start an empty `database` while `<workspace>/wonka.db` exists.

    The history and usage there would otherwise stay behind, unread, once the
    database setting names another file.
    """
    default = workspace / DATABASE
    if database.exists() or database.resolve() == default.resolve():
        return
    if default.exists():
        raise DatabaseMovedError(
            f"The configured database {database} does not exist, but "
            f"{default} does. Stop Wonka and copy {default} to {database}, or "
            f"set [paths] database to {default}."
        )


def open_store(workspace: Path, database: Path, host: GitHubHost = GITHUB_COM) -> Store:
    """The store of the workspace at `workspace`, the same one on every call.

    `database` is the live database file, `<workspace>/wonka.db` unless the
    config names another; the store uses it or a branch's copy of it, as
    `branch.database` chooses. `host` is the GitHub host the store's
    repositories are on: the configured one, which the settings pass.
    """
    with _guard:
        if (substitute := _substitutes.get(workspace)) is not None:
            return substitute
        store = _stores.get((workspace, database, host))
        if store is None:
            check_not_moved(workspace, database)
            store = SQLiteStore(branch.database(database), host, workspace / LOCKS)
            _stores[workspace, database, host] = store
        return store


@contextmanager
def substitute(workspace: Path, store: Store) -> Iterator[Store]:
    """Give `store` to every `open_store(workspace)` while the block runs."""
    with _guard:
        previous = _substitutes.get(workspace)
        _substitutes[workspace] = store
    try:
        yield store
    finally:
        with _guard:
            if previous is None:
                _substitutes.pop(workspace, None)
            else:
                _substitutes[workspace] = previous
