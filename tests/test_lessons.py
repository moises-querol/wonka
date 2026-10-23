from __future__ import annotations

from pathlib import Path

import pytest

from wonka.lessons import MAX_LESSONS, Lessons


@pytest.fixture
def lessons(tmp_path: Path) -> Lessons:
    return Lessons(tmp_path / "lessons")


def test_lessons_are_appended_with_the_issue_they_came_from(lessons: Lessons) -> None:
    added = lessons.add(
        "implement",
        "- Always run `ruff format` on changed files.\n"
        "covered: - Never skip a test.\n"
        "Some prose the model added.\n"
        "- Usually do something.",
        42,
    )

    assert added == ["- Always run `ruff format` on changed files. (#42)"]
    assert lessons.path("implement").read_text(encoding="utf-8") == (
        "- Always run `ruff format` on changed files. (#42)\n"
    )
    assert lessons.read("review") == []


def test_a_lesson_already_in_the_file_is_not_added_again(lessons: Lessons) -> None:
    lessons.add("review", "- Never mock the database in tests.", 1)

    added = lessons.add(
        "review",
        "- Never mock the **database** in tests (#7)\n"
        "- Always check the changelog.\n"
        "- Always check the changelog!",
        2,
    )

    assert added == ["- Always check the changelog. (#2)"]
    assert lessons.read("review") == [
        "- Never mock the database in tests. (#1)",
        "- Always check the changelog. (#2)",
    ]


def test_only_lesson_lines_of_a_file_people_edited_are_read(lessons: Lessons) -> None:
    lessons.folder.mkdir()
    lessons.path("implement").write_text(
        "# Lessons\n\n- Always keep imports at the top.\nA note.", encoding="utf-8"
    )

    lessons.add("implement", "- Never print secrets in tests.", 3)

    assert lessons.read("implement") == [
        "- Always keep imports at the top.",
        "- Never print secrets in tests. (#3)",
    ]
    assert (
        lessons.path("implement")
        .read_text(encoding="utf-8")
        .startswith("# Lessons\n\n- Always keep imports at the top.\nA note.\n- Never")
    )


def test_a_call_adds_a_few_short_lessons_and_the_file_stops_growing(
    lessons: Lessons,
) -> None:
    answer = "\n".join(f"- Always follow rule {number}." for number in range(10))

    assert len(lessons.add("implement", answer, 1)) == 3
    assert lessons.add("implement", f"- Always {'x' * 200}", 1) == []

    lessons.path("implement").write_text(
        "".join(f"- Never break rule {number}.\n" for number in range(MAX_LESSONS)),
        encoding="utf-8",
    )
    assert lessons.full("implement")
    assert lessons.add("implement", "- Always add one more.", 1) == []


def test_the_section_fences_each_kind_and_is_empty_without_lessons(
    lessons: Lessons,
) -> None:
    assert lessons.section("implement", "review") == ""

    lessons.add("review", "- Always check the docs.", 5)

    assert lessons.section("implement", "review") == (
        "Lessons learned on this repository:\n"
        '<lessons kind="review">\n- Always check the docs. (#5)\n</lessons>'
    )
