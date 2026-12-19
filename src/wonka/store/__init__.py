"""Wonka's state behind one `Store` interface.

`open_store` is the only place that names an implementation, so moving the
state to another database changes this module and the store's own; SQLite is
the only implementation so far. `substitute` puts another store in its place
for a workspace while a block runs, such as a test double.
"""

from __future__ import annotations

import threading
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from wonka.git import GITHUB_COM, GitHubHost
from wonka.store import branch
from wonka.store.sqlite import DATABASE, SQLiteStore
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
    "Checks",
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
    "open_store",
    "substitute",
]

# One store per workspace and host, so every caller shares its schema upgrade.
_stores: dict[tuple[Path, GitHubHost], Store] = {}
# The stores that take the place of a workspace's, whatever the host.
_substitutes: dict[Path, Store] = {}
_guard = threading.Lock()


def open_store(workspace: Path, host: GitHubHost = GITHUB_COM) -> Store:
    """The store of the workspace at `workspace`, the same one on every call.

    `host` is the GitHub host the store's repositories are on: the configured
    one, which the settings pass. The database is the workspace's `wonka.db`,
    or a branch's copy of it, as `branch.database` chooses.
    """
    with _guard:
        if (substitute := _substitutes.get(workspace)) is not None:
            return substitute
        store = _stores.get((workspace, host))
        if store is None:
            store = SQLiteStore(branch.database(workspace / DATABASE), host)
            _stores[workspace, host] = store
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
