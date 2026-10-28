from __future__ import annotations

from pathlib import Path

import pytest

from wonka.lessons import MAX_LESSONS, WINDOW, Lessons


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
        "#42",
    )

    assert added == ["- Always run `ruff format` on changed files. (#42)"]
    assert lessons.path("implement").read_text(encoding="utf-8") == (
        "- Always run `ruff format` on changed files. (#42)\n"
    )
    assert lessons.read("review") == []


def test_a_lesson_already_in_the_file_is_not_added_again(lessons: Lessons) -> None:
    lessons.add("review", "- Never mock the database in tests.", "#1")

    added = lessons.add(
        "review",
        "- Never mock the **database** in tests (#7)\n"
        "- Always check the changelog.\n"
        "- Always check the changelog!",
        "#2",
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

    lessons.add("implement", "- Never print secrets in tests.", "#3")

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

    assert len(lessons.add("implement", answer, "#1")) == 3
    assert lessons.add("implement", f"- Always {'x' * 200}", "#1") == []

    lessons.path("implement").write_text(
        "".join(f"- Never break rule {number}.\n" for number in range(MAX_LESSONS)),
        encoding="utf-8",
    )
    assert lessons.full("implement")
    assert lessons.add("implement", "- Always add one more.", "#1") == []


def test_the_section_fences_each_kind_and_is_empty_without_lessons(
    lessons: Lessons,
) -> None:
    assert lessons.section("implement", "review") == ""

    lessons.add("review", "- Always check the docs.", "#5")

    assert lessons.section("implement", "review") == (
        "Lessons learned on this repository:\n"
        '<lessons kind="review">\n- Always check the docs. (#5)\n</lessons>'
    )


def learned(count: int) -> str:
    """Lessons Wonka learned on issues 1 to `count`, oldest first."""
    return "".join(f"- Never break rule {n}. (#{n})\n" for n in range(1, count + 1))


def test_a_file_with_room_or_little_to_compile_needs_no_compilation(
    lessons: Lessons,
) -> None:
    lessons.folder.mkdir()
    path = lessons.path("implement")
    path.write_text(learned(MAX_LESSONS - 3), encoding="utf-8")
    assert lessons.compilation("implement") is None

    path.write_text(
        learned(WINDOW + 1)
        + "".join(f"- Always keep rule {n}.\n" for n in range(MAX_LESSONS)),
        encoding="utf-8",
    )
    assert lessons.compilation("implement") is None


def test_the_oldest_learned_lessons_are_chosen_and_a_person_s_are_kept(
    lessons: Lessons,
) -> None:
    lessons.folder.mkdir()
    lessons.path("implement").write_text(
        "- Always keep imports at the top.\n" + learned(MAX_LESSONS - 2),
        encoding="utf-8",
    )

    compilation = lessons.compilation("implement")

    assert compilation is not None
    older = MAX_LESSONS - 2 - WINDOW
    assert compilation.lessons == learned(older).splitlines()
    assert compilation.kept[0] == "- Always keep imports at the top."
    assert len(compilation.kept) == WINDOW + 1
    assert compilation.limit == older // 2


def test_compiled_lessons_replace_the_older_ones_which_are_archived(
    lessons: Lessons,
) -> None:
    lessons.folder.mkdir()
    lessons.path("implement").write_text(
        "# Lessons\n- Always keep imports at the top.\n" + learned(MAX_LESSONS - 1),
        encoding="utf-8",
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
    text = lessons.path("implement").read_text(encoding="utf-8")
    assert text.splitlines()[:4] == [
        "# Lessons",
        "- Always keep imports at the top.",
        *compiled,
    ]
    assert (
        lessons.read("implement")[3:] == learned(MAX_LESSONS - 1).splitlines()[-WINDOW:]
    )
    assert lessons.archive("implement").read_text(encoding="utf-8") == "".join(
        f"{lesson}\n" for lesson in compilation.lessons
    )
    assert lessons.add("implement", "- Always add one more.", "#50") == [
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
def test_an_unusable_compilation_leaves_the_file_as_it_is(
    lessons: Lessons, answer: str
) -> None:
    lessons.folder.mkdir()
    path = lessons.path("implement")
    path.write_text(learned(MAX_LESSONS), encoding="utf-8")
    compilation = lessons.compilation("implement")
    assert compilation is not None

    assert lessons.compile(compilation, answer) == []

    assert path.read_text(encoding="utf-8") == learned(MAX_LESSONS)
    assert not lessons.archive("implement").exists()


def test_a_file_changed_since_the_lessons_were_chosen_is_not_compiled(
    lessons: Lessons,
) -> None:
    lessons.folder.mkdir()
    lessons.path("implement").write_text(learned(MAX_LESSONS - 1), encoding="utf-8")
    compilation = lessons.compilation("implement")
    assert compilation is not None
    lessons.add("implement", "- Always add one from another issue.", "#99")

    assert lessons.compile(compilation, "- Never break the rules.") == []

    assert len(lessons.read("implement")) == MAX_LESSONS
