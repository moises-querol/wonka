"""The SQLite store's issue holds: a `flock` on a file per issue beside the
database, which the kernel releases when the holder dies."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import AbstractContextManager, contextmanager
from pathlib import Path

from wonka.git import IssueReference
from wonka.store.flock import holding, is_held, schema_shared
from wonka.store.sqlite_base import SQLiteBase


class SQLiteLocks(SQLiteBase):
    """Holds an issue, and tells whether any process holds one."""

    def _lock_file(self, issue: IssueReference) -> Path:
        return self._locks / issue.owner / issue.repository / f"{issue.number}.lock"

    @contextmanager
    def _hold(self, issue: IssueReference) -> Iterator[None]:
        # Upgrade first: once this process holds an issue, it cannot.
        self._ready()
        with (
            schema_shared(self._schema_locks),
            holding(self._lock_file(issue)),
            self._counting_hold(),
        ):
            yield

    def hold(self, issue: IssueReference) -> AbstractContextManager[None]:
        return self._hold(issue)

    def held(self, issue: IssueReference) -> bool:
        return is_held(self._lock_file(issue))
