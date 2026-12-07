"""Lessons Wonka learned on a repository, which its agents follow on every issue."""

from __future__ import annotations

import re
from dataclasses import dataclass

from wonka import prompts
from wonka.git import GitHubHost, IssueReference
from wonka.settings import keeps_lessons
from wonka.store import Lesson, Store
from wonka.workspace.log import LessonKind

MAX_LESSONS = 40
MAX_NEW_LESSONS = 3
MAX_LESSON_CHARS = 200
# The newest learned lessons, which are never compiled.
WINDOW = 20
COMPILED = "(compiled)"
_LESSON = re.compile(r"- (?:Always|Never) \S.*")
# Where a lesson came from, as Wonka shows it after the lesson: the issue it
# was learned on, or a compilation of older lessons. A model may copy one into
# its answer, so it is taken off what the model writes.
_SOURCE = re.compile(
    r"\s*\((?:(?:(?P<slug>[\w.-]+/[\w.-]+))?#(?P<number>\d+)|compiled)\)$"
)


def rule_words(lesson: str) -> str:
    """A lesson reduced to its lowercase words, without its source."""
    return " ".join(re.findall(r"\w+", _SOURCE.sub("", lesson).casefold()))


def render(lesson: Lesson, slug: str) -> str:
    """A lesson as agents and people read it, its source after it.

    A lesson learned on an issue of `slug` names it as `#N`, one learned on
    another repository's as `owner/repository#N`; a compiled lesson says so,
    and a person's lesson names no source.
    """
    if lesson.origin == "compiled":
        return f"{lesson.text} {COMPILED}"
    source = lesson.source
    if source is None:
        return lesson.text
    mention = (
        f"#{source.number}"
        if source.slug == slug
        else (f"{source.slug}#{source.number}")
    )
    return f"{lesson.text} ({mention})"


def parse(line: str, slug: str, host: GitHubHost) -> Lesson:
    """The lesson `render` shows as `line` for `slug`, its source taken off.

    `(#N)` names issue N of `slug` and `(owner/repository#N)` one of another
    repository, both on `host`, as the issue the lesson was learned on;
    `(compiled)` makes a compiled lesson, and no source a person's.
    """
    match = _SOURCE.search(line)
    if match is None:
        return Lesson(line, "person")
    text = line[: match.start()]
    if match["number"] is None:
        return Lesson(text, "compiled")
    source = IssueReference.from_slug(match["slug"] or slug, int(match["number"]), host)
    return Lesson(text, "learned", source)


def lesson_lines(text: str, slug: str, host: GitHubHost) -> list[Lesson]:
    """The lessons among the lines of a text, such as a lessons file of a
    Wonka before the store, read with `parse`; its other lines are ignored."""
    lines = (line.strip() for line in text.splitlines())
    return [parse(line, slug, host) for line in lines if _LESSON.fullmatch(line)]


def _well_formed(lesson: str) -> bool:
    return bool(_LESSON.fullmatch(lesson)) and len(lesson) <= MAX_LESSON_CHARS


@dataclass(frozen=True)
class Compilation:
    """The oldest learned lessons of a kind, to compile into at most `limit`."""

    kind: LessonKind
    seen: tuple[Lesson, ...]
    """Every lesson of the kind as it was when they were chosen."""
    lessons: list[Lesson]
    kept: list[Lesson]
    """The other lessons: the newest learned ones and any of a person's."""
    limit: int


@dataclass(frozen=True)
class Lessons:
    """A repository's lessons in the store, of each kind.

    A lesson is a line starting `- Always` or `- Never`. Wonka appends the
    ones it learns, and compiles the oldest when a kind has no room left.
    """

    store: Store
    slug: str

    def records(self, kind: LessonKind) -> list[Lesson]:
        """Return the active lessons of one kind, oldest first."""
        return self.store.lessons(self.slug, kind)

    def read(self, kind: LessonKind) -> list[str]:
        """Return the active lessons of one kind as read, oldest first."""
        return self.texts(self.records(kind))

    def texts(self, lessons: list[Lesson]) -> list[str]:
        """The lessons as agents and people read them, each with its source."""
        return [render(lesson, self.slug) for lesson in lessons]

    def name(self, kind: LessonKind) -> str:
        """How log messages name the lessons of one kind."""
        return f"the {kind} lessons of {self.slug}"

    def full(self, kind: LessonKind) -> bool:
        return len(self.records(kind)) >= MAX_LESSONS

    def compilation(self, kind: LessonKind) -> Compilation | None:
        """Choose the lessons to compile when the kind has no room to learn.

        Only lessons Wonka learned are compiled, and never the newest `WINDOW`
        of them, so recent ones stay as written. Returns None when there is
        room, or nothing old enough to compile.
        """
        existing = self.records(kind)
        if len(existing) + MAX_NEW_LESSONS <= MAX_LESSONS:
            return None
        learned = [lesson for lesson in existing if lesson.origin != "person"]
        older = learned[: max(len(learned) - WINDOW, 0)]
        if len(older) < 2:
            return None
        kept = [lesson for lesson in existing if lesson not in older]
        return Compilation(kind, tuple(existing), older, kept, len(older) // 2)

    def compile(self, compilation: Compilation, answer: str) -> list[str]:
        """Replace the chosen lessons by those of a model's answer.

        The answer must be at most `limit` lessons and nothing else, or the
        lessons are left as they are, so none is lost to a malformed answer.
        Neither are they changed when another call changed them since they
        were chosen. The store archives the replaced lessons. Returns the
        compiled lessons saved, or an empty list when nothing changed.
        """
        lessons = [
            _SOURCE.sub("", line.strip())
            for line in answer.splitlines()
            if line.strip()
        ]
        if (
            not lessons
            or len(lessons) > compilation.limit
            or not all(_well_formed(lesson) for lesson in lessons)
        ):
            return []
        saved = self.store.compile_lessons(
            self.slug,
            compilation.kind,
            compilation.seen,
            compilation.lessons,
            lessons,
        )
        return [f"{lesson} {COMPILED}" for lesson in lessons] if saved else []

    def section(self, *kinds: LessonKind) -> str:
        """Fence the lessons of each kind for an agent's request, if there are any.

        With `[retention]` `lessons` false, no lesson goes into a request.
        """
        if not keeps_lessons():
            return ""
        fenced = [
            prompts.fence("lessons", "\n".join(lessons), kind=kind)
            for kind in kinds
            if (lessons := self.read(kind))
        ]
        if not fenced:
            return ""
        return "Lessons learned on this repository:\n" + "\n\n".join(fenced)

    def add(
        self,
        kind: LessonKind,
        answer: str,
        source: IssueReference,
        source_url: str | None = None,
    ) -> list[str]:
        """Append the new lessons in a model's answer; return the ones added.

        Each is learned on the issue `source`, from what `source_url` points
        to when one thing taught it. Lines that are not lessons, are too long,
        or say what a lesson of the kind already says are left out, and a kind
        never grows beyond `MAX_LESSONS`. The store reads and appends in one
        step, so calls on other issues of the repository cannot lose each
        other's lessons.
        """

        def choose(existing: list[Lesson]) -> list[Lesson]:
            known = {rule_words(lesson.text) for lesson in existing}
            room = min(MAX_NEW_LESSONS, MAX_LESSONS - len(existing))
            added: list[Lesson] = []
            for line in answer.splitlines():
                if len(added) >= room:
                    break
                lesson = _SOURCE.sub("", line.strip())
                words = rule_words(lesson)
                if not _well_formed(lesson) or words in known:
                    continue
                known.add(words)
                added.append(Lesson(lesson, "learned", source, source_url))
            return added

        return self.texts(self.store.add_lessons(self.slug, kind, choose))
