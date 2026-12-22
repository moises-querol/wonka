"""The SQLite store's lessons: reading, appending, compiling, and forgetting
the lessons of a repository, whose SQL `lesson_rows` holds."""

from __future__ import annotations

import sqlite3
from collections.abc import Callable, Sequence
from datetime import datetime

from wonka.store import lesson_rows, sqlite_base, summaries
from wonka.store.lesson_rows import LessonStatus
from wonka.store.sqlite_base import split
from wonka.store.sqlite_issues import SQLiteIssues, drop_markers
from wonka.store.store import Lesson
from wonka.workspace.log import LessonKind


class SQLiteLessons(SQLiteIssues):
    """Keeps each repository's lessons, naming the issues they were learned on."""

    def _read_lessons(
        self,
        connection: sqlite3.Connection,
        slug: str,
        kind: LessonKind,
        status: LessonStatus = "active",
    ) -> list[tuple[int, Lesson]]:
        return lesson_rows.read(connection, self._names(slug), kind, status, self.host)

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
        lesson_rows.insert(
            connection,
            repository,
            kind,
            status,
            position,
            lesson,
            source,
            sqlite_base.now(),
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
            archived_at = sqlite_base.now()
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
        drop_markers(connection, {int(row[1]) for row in rows if row[1] is not None})
        return len(rows)

    def forget_lessons(self, slug: str) -> int:
        owner, name = split(slug)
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
                summaries.utc(before),
            )
