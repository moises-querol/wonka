"""Lessons Wonka learned on a repository, which its agents follow on every issue."""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

from wonka import prompts
from wonka.workspace import LessonKind

MAX_LESSONS = 40
MAX_NEW_LESSONS = 3
MAX_LESSON_CHARS = 200
_LESSON = re.compile(r"- (?:Always|Never) \S.*")
# The issue a lesson was learned on, which Wonka adds after it.
_SOURCE = re.compile(r"\s*\(#\d+\)$")


def _words(lesson: str) -> str:
    """A lesson reduced to its lowercase words, without its source."""
    return " ".join(re.findall(r"\w+", _SOURCE.sub("", lesson).casefold()))


def _lessons(text: str) -> list[str]:
    """The lesson lines of a file's text; its other lines are ignored."""
    lines = (line.strip() for line in text.splitlines())
    return [line for line in lines if _LESSON.fullmatch(line)]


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

    def _text(self, kind: LessonKind) -> str:
        path = self.path(kind)
        return path.read_text(encoding="utf-8") if path.is_file() else ""

    def full(self, kind: LessonKind) -> bool:
        return len(self.read(kind)) >= MAX_LESSONS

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
