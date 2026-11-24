from __future__ import annotations

import multiprocessing
from functools import partial
from typing import TYPE_CHECKING

import pytest

from wonka.git import IssueReference
from wonka.store import Lesson, Store

if TYPE_CHECKING:
    from multiprocessing.synchronize import Event

SLUG = "acme/widgets"
SOURCE = IssueReference("acme", "widgets", 1)


def _learned(*texts: str) -> list[Lesson]:
    return [Lesson(text, "learned", SOURCE) for text in texts]


def _texts(lessons: list[Lesson]) -> list[str]:
    return [lesson.text for lesson in lessons]


# How long a process waits for the others, so one that died fails the test.
_TIMEOUT_SECONDS = 30
# How many lessons each of the racing processes adds, one call at a time.
_LESSONS_PER_PROCESS = 25


def test_a_repository_starts_with_no_lessons(store: Store) -> None:
    assert store.lessons(SLUG, "implement") == []
    assert store.archived_lessons(SLUG, "implement") == []


def test_added_lessons_follow_the_earlier_ones(store: Store) -> None:
    assert store.add_lessons(SLUG, "implement", lambda _: _learned("- Always a.")) == (
        _learned("- Always a.")
    )
    store.add_lessons(
        SLUG, "implement", lambda _: _learned("- Always b.", "- Never c.")
    )

    assert store.lessons(SLUG, "implement") == _learned(
        "- Always a.", "- Always b.", "- Never c."
    )


def test_a_lesson_keeps_where_it_came_from(store: Store) -> None:
    other = IssueReference("acme", "gadgets", 9)
    lessons = [
        Lesson(
            "- Always a.", "learned", other, "https://github.com/acme/gadgets/pull/9"
        ),
        Lesson("- Always b.", "person"),
        Lesson("- Always c.", "compiled"),
    ]
    store.add_lessons(SLUG, "implement", lambda _: lessons)

    assert store.lessons(SLUG, "implement") == lessons


@pytest.mark.parametrize(
    "lesson",
    [
        Lesson("- Always a.", "learned"),
        Lesson("- Always a.", "person", SOURCE),
        Lesson("- Always a.", "compiled", SOURCE),
    ],
)
def test_only_a_learned_lesson_names_a_source(store: Store, lesson: Lesson) -> None:
    with pytest.raises(ValueError, match=r"'- Always a\.'"):
        store.add_lessons(SLUG, "implement", lambda _: [lesson])

    assert store.lessons(SLUG, "implement") == []


def test_lessons_are_kept_per_repository_and_kind(store: Store) -> None:
    store.add_lessons(SLUG, "implement", lambda _: _learned("- Always a."))
    store.add_lessons(SLUG, "review", lambda _: _learned("- Always b."))
    store.add_lessons("acme/gadgets", "implement", lambda _: _learned("- Always c."))

    assert _texts(store.lessons(SLUG, "implement")) == ["- Always a."]
    assert _texts(store.lessons(SLUG, "review")) == ["- Always b."]
    assert _texts(store.lessons("acme/gadgets", "implement")) == ["- Always c."]


def test_choose_sees_the_current_lessons_and_may_add_none(store: Store) -> None:
    store.add_lessons(SLUG, "implement", lambda _: _learned("- Always a."))
    seen: list[list[Lesson]] = []

    def choose(existing: list[Lesson]) -> list[Lesson]:
        seen.append(existing)
        return []

    assert store.add_lessons(SLUG, "implement", choose) == []
    assert seen == [_learned("- Always a.")]
    assert store.lessons(SLUG, "implement") == _learned("- Always a.")


def test_compiling_puts_the_compiled_lessons_where_the_oldest_replaced_was(
    store: Store,
) -> None:
    lessons = _learned("- Always a.", "- Always b.", "- Always c.", "- Always d.")
    store.add_lessons(SLUG, "implement", lambda _: lessons)

    compiled = store.compile_lessons(
        SLUG, "implement", lessons, [lessons[1], lessons[3]], ["- Always bd."]
    )

    assert compiled is True
    assert store.lessons(SLUG, "implement") == [
        lessons[0],
        Lesson("- Always bd.", "compiled"),
        lessons[2],
    ]
    assert store.archived_lessons(SLUG, "implement") == [lessons[1], lessons[3]]


def test_lessons_added_after_a_compilation_come_last(store: Store) -> None:
    lessons = _learned("- Always a.", "- Always b.", "- Always c.")
    store.add_lessons(SLUG, "implement", lambda _: lessons)
    store.compile_lessons(SLUG, "implement", lessons, lessons[:2], ["- Always ab."])

    store.add_lessons(SLUG, "implement", lambda _: _learned("- Always e."))

    assert _texts(store.lessons(SLUG, "implement")) == [
        "- Always ab.",
        "- Always c.",
        "- Always e.",
    ]


def test_compiling_changes_nothing_once_the_lessons_changed(store: Store) -> None:
    seen = _learned("- Always a.", "- Always b.")
    store.add_lessons(SLUG, "implement", lambda _: seen)
    store.add_lessons(SLUG, "implement", lambda _: _learned("- Always c."))

    compiled = store.compile_lessons(SLUG, "implement", seen, seen, ["- Always ab."])

    assert compiled is False
    assert store.lessons(SLUG, "implement") == [*seen, *_learned("- Always c.")]
    assert store.archived_lessons(SLUG, "implement") == []


def test_archived_lessons_are_added_after_the_archive_and_never_active(
    store: Store,
) -> None:
    lessons = _learned("- Always a.", "- Always b.", "- Always c.")
    store.add_lessons(SLUG, "implement", lambda _: lessons)
    store.compile_lessons(SLUG, "implement", lessons, lessons[:2], ["- Always ab."])
    seen: list[list[Lesson]] = []
    archived = [Lesson("- Never d.", "person"), *_learned("- Never e.")]

    def choose(existing: list[Lesson]) -> list[Lesson]:
        seen.append(existing)
        return archived

    added = store.add_archived_lessons(SLUG, "implement", choose)

    assert added == archived
    assert seen == [lessons[:2]]
    assert store.archived_lessons(SLUG, "implement") == [*lessons[:2], *archived]
    assert store.lessons(SLUG, "implement") == [
        Lesson("- Always ab.", "compiled"),
        lessons[2],
    ]


def test_lessons_added_after_archived_ones_follow_the_active_ones(
    store: Store,
) -> None:
    store.add_lessons(SLUG, "review", lambda _: _learned("- Always a."))
    store.add_archived_lessons(SLUG, "review", lambda _: _learned("- Never b."))
    assert store.add_archived_lessons(SLUG, "review", lambda _: []) == []

    store.add_lessons(SLUG, "review", lambda _: _learned("- Always c."))

    assert _texts(store.lessons(SLUG, "review")) == ["- Always a.", "- Always c."]
    assert _texts(store.archived_lessons(SLUG, "review")) == ["- Never b."]
    assert store.archived_lessons(SLUG, "implement") == []


def _numbered(name: str, existing: list[Lesson]) -> list[Lesson]:
    """A lesson naming its writer and how many lessons it saw before it."""
    return _learned(f"- Always {name} after {len(existing)}.")


def _add_lessons(store: Store, name: str, start: Event) -> None:
    """Add numbered lessons one call at a time once every process started."""
    start.wait(_TIMEOUT_SECONDS)
    for _ in range(_LESSONS_PER_PROCESS):
        store.add_lessons(SLUG, "implement", partial(_numbered, name))


def test_two_processes_adding_lessons_at_once_lose_none(store: Store) -> None:
    """Each lesson counts the ones its call saw: two calls that read the same
    lessons would number theirs alike, and a lost one would leave a gap."""
    context = multiprocessing.get_context("spawn")
    start = context.Event()
    writers = [
        context.Process(target=_add_lessons, args=(store, name, start), daemon=True)
        for name in ("first", "second")
    ]
    for writer in writers:
        writer.start()
    start.set()
    for writer in writers:
        writer.join(_TIMEOUT_SECONDS)

    assert [writer.exitcode for writer in writers] == [0, 0]
    lessons = _texts(store.lessons(SLUG, "implement"))
    assert len(lessons) == 2 * _LESSONS_PER_PROCESS
    for index, lesson in enumerate(lessons):
        assert lesson.endswith(f" after {index}.")
    for name in ("first", "second"):
        assert sum(f" {name} " in lesson for lesson in lessons) == _LESSONS_PER_PROCESS
