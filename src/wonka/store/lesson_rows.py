"""The SQL of the `lessons` table and the lessons it reads back."""

from __future__ import annotations

import sqlite3
from collections.abc import Sequence
from typing import Literal, cast

from wonka.git import GitHubHost, IssueReference
from wonka.store.store import Lesson, LessonOrigin
from wonka.workspace.log import LessonKind

# The status of the lessons a read or an append is about.
LessonStatus = Literal["active", "archived"]
_READ = (
    "SELECT lessons.id, lessons.lesson, lessons.origin, sources.owner, "
    "sources.name, source.number, lessons.source_url "
    "FROM lessons JOIN repositories ON repositories.id = lessons.repository_id "
    "LEFT JOIN issues AS source ON source.id = lessons.source_issue_id "
    "LEFT JOIN repositories AS sources ON sources.id = source.repository_id "
    "WHERE repositories.host = ? AND repositories.owner = ? "
    "AND repositories.name = ? AND lessons.kind = ? AND lessons.status = ? "
)
_ORDER: dict[LessonStatus, str] = {
    "active": "ORDER BY lessons.position, lessons.id",
    # Archived lessons in the order they were archived, which sets `updated_at`.
    "archived": "ORDER BY lessons.updated_at, lessons.position, lessons.id",
}
_INSERT = (
    "INSERT INTO lessons (repository_id, kind, status, origin, position, lesson, "
    "source_issue_id, source_url, created_at, updated_at) "
    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"
)


def _lesson(row: Sequence[object], host: GitHubHost) -> Lesson:
    _, text, origin, owner, name, number, url = row
    source = (
        None
        if number is None
        else IssueReference(str(owner), str(name), cast(int, number), host)
    )
    return Lesson(str(text), cast(LessonOrigin, origin), source, cast(str | None, url))


def read(
    connection: sqlite3.Connection,
    names: tuple[str, str, str],
    kind: LessonKind,
    status: LessonStatus,
    host: GitHubHost,
) -> list[tuple[int, Lesson]]:
    """Each lesson of the repository's host, owner, and name, with its id."""
    rows = connection.execute(_READ + _ORDER[status], (*names, kind, status)).fetchall()
    return [(int(row[0]), _lesson(row, host)) for row in rows]


def insert(
    connection: sqlite3.Connection,
    repository: int,
    kind: LessonKind,
    status: LessonStatus,
    position: int,
    lesson: Lesson,
    source: int | None,
    now: str,
) -> None:
    """Add a lesson at `position`, `source` the id of the issue it names."""
    connection.execute(
        _INSERT,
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
