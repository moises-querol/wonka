from __future__ import annotations

from pathlib import Path

import pytest

from wonka.git import GitHubHost, IssueReference
from wonka.lessons import MAX_LESSONS, WINDOW, Lessons, lesson_lines, parse, render
from wonka.store import Lesson, open_store
from wonka.workspace.log import LessonKind

SLUG = "acme/widgets"


def issue(number: int) -> IssueReference:
    return IssueReference("acme", "widgets", number)


@pytest.fixture
def lessons(tmp_path: Path) -> Lessons:
    return Lessons(open_store(tmp_path), SLUG)


def seed(lessons: Lessons, kind: LessonKind, records: list[Lesson]) -> None:
    """Store lessons as they are, as earlier calls left them."""
    lessons.store.add_lessons(SLUG, kind, lambda existing: records)


def learned(count: int) -> list[Lesson]:
    """Lessons Wonka learned on issues 1 to `count`, oldest first."""
    return [
        Lesson(f"- Never break rule {n}.", "learned", issue(n))
        for n in range(1, count + 1)
    ]


def texts(records: list[Lesson]) -> list[str]:
    return [render(record, SLUG) for record in records]


def person(*lines: str) -> list[Lesson]:
    return [Lesson(line, "person") for line in lines]


def test_a_lesson_shows_where_it_came_from() -> None:
    assert render(Lesson("- Always a.", "learned", issue(4)), SLUG) == (
        "- Always a. (#4)"
    )
    other = IssueReference("acme", "gadgets", 9)
    assert render(Lesson("- Always a.", "learned", other), SLUG) == (
        "- Always a. (acme/gadgets#9)"
    )
    assert render(Lesson("- Always a.", "compiled"), SLUG) == "- Always a. (compiled)"
    assert render(Lesson("- Always a.", "person"), SLUG) == "- Always a."


def test_lessons_are_appended_with_the_issue_they_came_from(lessons: Lessons) -> None:
    added = lessons.add(
        "implement",
        "- Always run `ruff format` on changed files.\n"
        "covered: - Never skip a test.\n"
        "Some prose the model added.\n"
        "- Usually do something.",
        issue(42),
    )

    assert added == ["- Always run `ruff format` on changed files. (#42)"]
    assert lessons.read("implement") == added
    assert lessons.read("review") == []
    assert Lessons(lessons.store, "acme/gadgets").read("implement") == []


def test_a_lesson_already_kept_is_not_added_again(lessons: Lessons) -> None:
    lessons.add("review", "- Never mock the database in tests.", issue(1))

    added = lessons.add(
        "review",
        "- Never mock the **database** in tests (#7)\n"
        "- Always check the changelog.\n"
        "- Always check the changelog!",
        issue(2),
    )

    assert added == ["- Always check the changelog. (#2)"]
    assert lessons.read("review") == [
        "- Never mock the database in tests. (#1)",
        "- Always check the changelog. (#2)",
    ]


def test_a_call_adds_a_few_short_lessons_and_a_kind_stops_growing(
    lessons: Lessons,
) -> None:
    answer = "\n".join(f"- Always follow rule {number}." for number in range(10))

    assert len(lessons.add("implement", answer, issue(1))) == 3
    assert lessons.add("implement", f"- Always {'x' * 200}", issue(1)) == []

    seed(lessons, "implement", person(*(f"- Never break rule {n}." for n in range(37))))
    assert lessons.full("implement")
    assert lessons.add("implement", "- Always add one more.", issue(1)) == []


def test_the_section_fences_each_kind_and_is_empty_without_lessons(
    lessons: Lessons,
) -> None:
    assert lessons.section("implement", "review") == ""

    lessons.add("review", "- Always check the docs.", issue(5))

    assert lessons.section("implement", "review") == (
        "Lessons learned on this repository:\n"
        '<lessons kind="review">\n- Always check the docs. (#5)\n</lessons>'
    )


def test_lessons_with_room_or_little_to_compile_need_no_compilation(
    tmp_path: Path,
) -> None:
    roomy = Lessons(open_store(tmp_path / "roomy"), SLUG)
    seed(roomy, "implement", learned(MAX_LESSONS - 3))
    assert roomy.compilation("implement") is None

    unsourced = Lessons(open_store(tmp_path / "unsourced"), SLUG)
    seed(
        unsourced,
        "implement",
        learned(WINDOW + 1)
        + person(*(f"- Always keep rule {n}." for n in range(MAX_LESSONS))),
    )
    assert unsourced.compilation("implement") is None


def test_the_oldest_learned_lessons_are_chosen_and_unsourced_ones_are_kept(
    lessons: Lessons,
) -> None:
    seed(
        lessons,
        "implement",
        [*person("- Always keep imports at the top."), *learned(MAX_LESSONS - 2)],
    )

    compilation = lessons.compilation("implement")

    assert compilation is not None
    older = MAX_LESSONS - 2 - WINDOW
    assert compilation.lessons == learned(older)
    assert compilation.kept[0] == Lesson("- Always keep imports at the top.", "person")
    assert len(compilation.kept) == WINDOW + 1
    assert compilation.limit == older // 2


def test_compiled_lessons_replace_the_older_ones_which_are_archived(
    lessons: Lessons,
) -> None:
    seed(
        lessons,
        "implement",
        [*person("- Always keep imports at the top."), *learned(MAX_LESSONS - 1)],
    )
    compilation = lessons.compilation("implement")
    assert compilation is not None

    compiled = lessons.compile(
        compilation, "- Never break the rules 1 to 19.\n\n- Always test.\n"
    )

    assert compiled == [
        "- Never break the rules 1 to 19. (compiled)",
        "- Always test. (compiled)",
    ]
    assert lessons.read("implement") == [
        "- Always keep imports at the top.",
        *compiled,
        *texts(learned(MAX_LESSONS - 1)[-WINDOW:]),
    ]
    assert lessons.store.archived_lessons(SLUG, "implement") == compilation.lessons
    assert lessons.add("implement", "- Always add one more.", issue(50)) == [
        "- Always add one more. (#50)"
    ]


@pytest.mark.parametrize(
    "answer",
    [
        "",
        "".join(f"- Never break rule {n}.\n" for n in range(11)),
        "- Never break the rules.\nI merged them.",
        "- Always " + "x" * 200,
    ],
)
def test_an_unusable_compilation_leaves_the_lessons_as_they_are(
    lessons: Lessons, answer: str
) -> None:
    seed(lessons, "implement", learned(MAX_LESSONS))
    compilation = lessons.compilation("implement")
    assert compilation is not None

    assert lessons.compile(compilation, answer) == []

    assert lessons.read("implement") == texts(learned(MAX_LESSONS))
    assert lessons.store.archived_lessons(SLUG, "implement") == []


def test_lessons_changed_since_they_were_chosen_are_not_compiled(
    lessons: Lessons,
) -> None:
    seed(lessons, "implement", learned(MAX_LESSONS - 1))
    compilation = lessons.compilation("implement")
    assert compilation is not None
    lessons.add("implement", "- Always add one from another issue.", issue(99))

    assert lessons.compile(compilation, "- Never break the rules.") == []

    assert len(lessons.read("implement")) == MAX_LESSONS


def test_an_added_lesson_keeps_its_source_issue_and_url(lessons: Lessons) -> None:
    url = "https://github.com/acme/widgets/pull/3#discussion_r1"
    other = IssueReference("acme", "gadgets", 3)

    added = lessons.add("review", "- Always check the docs. (#3)", other, url)

    assert added == ["- Always check the docs. (acme/gadgets#3)"]
    assert lessons.store.lessons(SLUG, "review") == [
        Lesson("- Always check the docs.", "learned", other, url)
    ]


ENTERPRISE = GitHubHost("https://github.example.com")


@pytest.mark.parametrize(
    ("line", "lesson"),
    [
        (
            "- Always a. (#3)",
            Lesson(
                "- Always a.",
                "learned",
                IssueReference("acme", "widgets", 3, ENTERPRISE),
            ),
        ),
        (
            "- Always a. (acme/gadgets#9)",
            Lesson(
                "- Always a.",
                "learned",
                IssueReference("acme", "gadgets", 9, ENTERPRISE),
            ),
        ),
        ("- Always a. (compiled)", Lesson("- Always a.", "compiled")),
        ("- Always a.", Lesson("- Always a.", "person")),
        ("- Always a (b).", Lesson("- Always a (b).", "person")),
    ],
)
def test_parse_reads_a_lesson_with_the_source_render_shows(
    line: str, lesson: Lesson
) -> None:
    assert parse(line, SLUG, ENTERPRISE) == lesson
    assert render(lesson, SLUG) == line


def test_lesson_lines_keep_only_the_lessons_of_a_text() -> None:
    text = "# Implement\n\n  - Always a. (#3)\nnot a lesson\n- Never b.\n- Maybe c.\n"

    assert lesson_lines(text, SLUG, ENTERPRISE) == [
        Lesson(
            "- Always a.", "learned", IssueReference("acme", "widgets", 3, ENTERPRISE)
        ),
        Lesson("- Never b.", "person"),
    ]
