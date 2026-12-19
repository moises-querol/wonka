"""The SQL of the inbox: every unfinished issue that waits for a person.

It reads only columns of `issues`: `waiting` is stored as each log is saved,
and the other fields are computed from the log as each row is read, so only
the waiting rows' logs are parsed, by SQLite, and none in Python.
"""

from __future__ import annotations

import sqlite3

from wonka.store.store import WaitingIssue
from wonka.workspace.log import FINISHED

# By `issues_unfinished`, whose condition it repeats, so it reads the few
# unfinished issues rather than every issue the store ever held. It also
# leaves out a finished status, which `finished_at` should already have.
_WAITING = (
    "SELECT repositories.owner || '/' || repositories.name, issues.number, "  # noqa: S608
    "issues.title, issues.waiting, issues.waiting_phase, "
    "issues.waiting_next_step, issues.waiting_since, issues.issue_url, "
    "issues.pull_request_url, issues.log_version "
    "FROM issues INDEXED BY issues_unfinished CROSS JOIN repositories "
    "ON repositories.id = issues.repository_id "
    "WHERE repositories.host = ? AND issues.finished_at IS NULL "
    "AND (issues.log IS NOT NULL OR issues.plan IS NOT NULL) "
    "AND issues.waiting IS NOT NULL "
    f"AND (issues.status IS NULL OR issues.status NOT IN "
    f"({', '.join('?' * len(FINISHED))})) "
    "ORDER BY issues.number, issues.id"
)


def read(connection: sqlite3.Connection, host: str) -> list[WaitingIssue]:
    """Every unfinished issue on `host` that waits, by number."""
    rows = connection.execute(_WAITING, (host, *FINISHED)).fetchall()
    return [
        WaitingIssue(
            slug=str(row[0]),
            number=int(row[1]),
            title=row[2],
            situation=str(row[3]),
            phase=row[4],
            next_step=row[5],
            since=row[6],
            issue_url=row[7],
            pull_request_url=row[8],
            log_version=row[9],
        )
        for row in rows
    ]
