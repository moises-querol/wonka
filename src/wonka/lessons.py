"""Lessons Wonka learned on a repository, which its agents follow on every issue."""

from __future__ import annotations

import re
import threading
from dataclasses import dataclass
from pathlib import Path

from wonka import prompts
from wonka.workspace import LessonKind

MAX_LESSONS = 40
MAX_NEW_LESSONS = 3
MAX_LESSON_CHARS = 200
# The newest learned lessons, which are never compiled.
WINDOW = 20
COMPILED = "(compiled)"
_LESSON = re.compile(r"- (?:Always|Never) \S.*")
# Where a lesson came from, which Wonka adds after it: the issue it was learned
# on, or a compilation of older lessons. A lesson without one is a person's.
_SOURCE = re.compile(r"\s*\((?:#\d+|compiled)\)$")
# Steps of different issues run at once in `wonka serve`; each read-then-write
# of a lessons file holds this, so none loses another's lessons.
_WRITING = threading.Lock()


def _words(lesson: str) -> str:
    """A lesson reduced to its lowercase words, without its source."""
    return " ".join(re.findall(r"\w+", _SOURCE.sub("", lesson).casefold()))


def _lessons(text: str) -> list[str]:
    """The lesson lines of a file's text; its other lines are ignored."""
    lines = (line.strip() for line in text.splitlines())
    return [line for line in lines if _LESSON.fullmatch(line)]


@dataclass(frozen=True)
class Compilation:
    """The oldest learned lessons of a file, to compile into at most `limit`."""

    kind: LessonKind
    text: str
    """The file as it was when they were chosen."""
    lessons: list[str]
    kept: list[str]
    """The file's other lessons: the newest learned ones and every person's."""
    limit: int


@dataclass(frozen=True)
class Lessons:
    """A repository's lessons folder: one file of lessons for each kind.

    A lesson is a line starting `- Always` or `- Never`. People may edit the
    files; Wonka only reads those lines and appends new ones.
    """

    folder: Path

    def path(self, kind: LessonKind) -> Path:
        return self.folder / f"{kind}.md"

    def read(self, kind: LessonKind) -> list[str]:
        """Return the lessons of one kind; other lines of the file are ignored."""
        return _lessons(self._text(kind))

    def archive(self, kind: LessonKind) -> Path:
        """The file that keeps the lessons a compilation replaced."""
        return self.folder / f"{kind}.archive.md"

    def _text(self, kind: LessonKind) -> str:
        path = self.path(kind)
        return path.read_text(encoding="utf-8") if path.is_file() else ""

    def full(self, kind: LessonKind) -> bool:
        return len(self.read(kind)) >= MAX_LESSONS

    def compilation(self, kind: LessonKind) -> Compilation | None:
        """Choose the lessons to compile when the file has no room to learn.

        Only lessons Wonka learned are compiled, and never the newest `WINDOW`
        of them, so a person's lessons and recent ones stay as written.
        Returns None when there is room, or nothing old enough to compile.
        """
        text = self._text(kind)
        existing = _lessons(text)
        if len(existing) + MAX_NEW_LESSONS <= MAX_LESSONS:
            return None
        learned = [lesson for lesson in existing if _SOURCE.search(lesson)]
        older = learned[: max(len(learned) - WINDOW, 0)]
        if len(older) < 2:
            return None
        kept = [lesson for lesson in existing if lesson not in older]
        return Compilation(kind, text, older, kept, len(older) // 2)

    def compile(self, compilation: Compilation, answer: str) -> list[str]:
        """Replace the chosen lessons by those of a model's answer.

        The answer must be at most `limit` lessons and nothing else, or the file
        is left as it is, so no lesson is lost to a malformed answer. Neither is
        it changed when another call changed it since the lessons were chosen.
        The replaced lessons are appended to the archive first. Returns the
        compiled lessons written, or an empty list when the file is unchanged.
        """
        lessons = [
            _SOURCE.sub("", line.strip())
            for line in answer.splitlines()
            if line.strip()
        ]
        if (
            not lessons
            or len(lessons) > compilation.limit
            or not all(
                _LESSON.fullmatch(lesson) and len(lesson) <= MAX_LESSON_CHARS
                for lesson in lessons
            )
        ):
            return []
        with _WRITING:
            kind = compilation.kind
            if self._text(kind) != compilation.text:
                return []
            compiled = [f"{lesson} {COMPILED}" for lesson in lessons]
            replaced = set(compilation.lessons)
            lines: list[str] = []
            for line in compilation.text.splitlines():
                if line.strip() not in replaced:
                    lines.append(line)
                elif compiled[0] not in lines:
                    # The compiled lessons take the place of the oldest one.
                    lines.extend(compiled)
            with self.archive(kind).open("a", encoding="utf-8") as handle:
                handle.write("".join(f"{lesson}\n" for lesson in compilation.lessons))
            path = self.path(kind)
            temporary = path.with_suffix(".tmp")
            temporary.write_text(
                "".join(f"{line}\n" for line in lines), encoding="utf-8"
            )
            temporary.replace(path)
            return compiled

    def section(self, *kinds: LessonKind) -> str:
        """Fence the lessons of each kind for an agent's request, if there are any."""
        fenced = [
            prompts.fence("lessons", "\n".join(lessons), kind=kind)
            for kind in kinds
            if (lessons := self.read(kind))
        ]
        if not fenced:
            return ""
        return "Lessons learned on this repository:\n" + "\n\n".join(fenced)

    def add(self, kind: LessonKind, answer: str, number: int) -> list[str]:
        """Append the new lessons in a model's answer; return the lines added.

        Lines that are not lessons, are too long, or say what a lesson in the
        file already says are left out, and the file never grows beyond
        `MAX_LESSONS`. The new lines are appended in one write, so calls on
        other issues of the repository cannot lose each other's lessons.
        """
        with _WRITING:
            text = self._text(kind)
            existing = _lessons(text)
            known = {_words(lesson) for lesson in existing}
            room = min(MAX_NEW_LESSONS, MAX_LESSONS - len(existing))
            added: list[str] = []
            for line in answer.splitlines():
                if len(added) >= room:
                    break
                lesson = _SOURCE.sub("", line.strip())
                words = _words(lesson)
                if (
                    not _LESSON.fullmatch(lesson)
                    or len(lesson) > MAX_LESSON_CHARS
                    or words in known
                ):
                    continue
                known.add(words)
                added.append(f"{lesson} (#{number})")
            if not added:
                return []
            self.folder.mkdir(parents=True, exist_ok=True)
            # A file a person edited may not end its last line.
            start = "\n" if text and not text.endswith("\n") else ""
            with self.path(kind).open("a", encoding="utf-8") as handle:
                handle.write(start + "".join(f"{lesson}\n" for lesson in added))
            return added
