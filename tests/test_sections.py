from __future__ import annotations

import pytest

from wonka.plan.sections import (
    acceptance_criteria,
    category,
    for_a_person,
    refusal,
    split_for_a_person,
    steps,
    too_large,
)

PLAN = """\
## Summary
Add a feature.

## Acceptance criteria
- [ ] The feature works
- [x] `wonka --help` lists the
  new command
1. **Docs** are updated.

## For a Person
- Enable the feature flag.

## Documentation
- README.md
"""


@pytest.mark.parametrize(
    ("plan", "reason"),
    [
        ("## Refused\nIt deletes every file.\n", "It deletes every file."),
        ("\n  ## refused  \n\n It deletes every file. ", "It deletes every file."),
        ("## Refused", "The planning agent gave no reason."),
        ("## Summary\nAdd it.\n\n## Refused\nNo.", None),
        ("# Refused\nNo.", None),
    ],
)
def test_refusal_is_read_only_from_the_first_line(
    plan: str, reason: str | None
) -> None:
    assert refusal(plan) == reason


def test_acceptance_criteria_are_read_from_their_section_only() -> None:
    assert acceptance_criteria(PLAN) == [
        "The feature works",
        "`wonka --help` lists the new command",
        "**Docs** are updated.",
    ]
    assert acceptance_criteria("# Generated plan\n") == []


def test_steps_are_read_with_their_continuations_folded_in() -> None:
    plan = """\
## Steps
1. Change `src/wonka/workspace.py`.
   Keep the change small.
2. Add a test.

## Acceptance criteria
- [x] It works
"""
    assert steps(plan) == [
        "Change `src/wonka/workspace.py`. Keep the change small.",
        "Add a test.",
    ]
    assert steps("# Generated plan\n") == []


def test_a_step_with_sub_bullets_counts_once() -> None:
    plan = """\
## Steps
1. Create `src/wonka/work/feature.py`.
   - add the parser
   - add the tests
2. Update `docs/guide.md`.
"""
    assert steps(plan) == [
        "Create `src/wonka/work/feature.py`. add the parser add the tests",
        "Update `docs/guide.md`.",
    ]


def test_an_indented_list_is_read_at_its_own_indentation() -> None:
    plan = """\
## Steps
  1. Change `src/wonka/workspace.py`.
     - keep the change small
  2. Add a test.

## Acceptance criteria
 - [ ] The feature works
 - [ ] The docs are updated
"""
    assert steps(plan) == [
        "Change `src/wonka/workspace.py`. keep the change small",
        "Add a test.",
    ]
    assert acceptance_criteria(plan) == ["The feature works", "The docs are updated"]


def test_too_large_reads_the_proposed_split_until_the_next_heading() -> None:
    plan = """\
## Summary
Split it.

## TOO LARGE
- **Add the parser**: parse one file.
- **Add the command**: print it.

## Risks
None.
"""

    assert too_large(plan) == (
        "- **Add the parser**: parse one file.\n- **Add the command**: print it."
    )


@pytest.mark.parametrize(
    "plan", ["# Generated plan\n", "## Too small\n- Add it.\n", ""]
)
def test_a_plan_without_the_section_is_not_too_large(plan: str) -> None:
    assert too_large(plan) is None


def test_category_reads_the_type_and_size_whatever_the_heading_case() -> None:
    assert category("## CATEGORY\nfeat, S\n") == {"type": "feat", "size": "S"}
    assert category("# Generated plan\n") == {}
    assert category("## Category\n\n  \n") == {}


def test_category_reads_only_the_first_non_empty_line() -> None:
    assert category("## Category\n\nfeat, S\nbanana, L\n") == {
        "type": "feat",
        "size": "S",
    }
    assert category("## Category\nbanana\nfeat, S\n") == {}


@pytest.mark.parametrize(
    ("line", "found"),
    [
        ("feat, S", {"type": "feat", "size": "S"}),
        ("banana, S", {"size": "S"}),
        ("feat, banana", {"type": "feat"}),
        ("feat", {"type": "feat"}),
        ("banana", {}),
        ("", {}),
    ],
)
def test_category_keeps_the_half_it_can_read(line: str, found: dict[str, str]) -> None:
    assert category(f"## Category\n{line}\n") == found


@pytest.mark.parametrize(
    ("line", "found"),
    [
        ("`feat`, `S`", {"type": "feat", "size": "S"}),
        ("feat, s", {"type": "feat", "size": "S"}),
        ("**fix**, **S**", {"type": "fix", "size": "S"}),
        ("Feat, M", {"type": "feat", "size": "M"}),
    ],
)
def test_category_reads_the_decorated_and_lower_case_formats(
    line: str, found: dict[str, str]
) -> None:
    plan = f"""\
## Category
{line}
"""

    assert category(plan) == found


def test_for_a_person_runs_until_the_next_heading_whatever_its_case() -> None:
    assert for_a_person(PLAN) == "## For a Person\n- Enable the feature flag."
    assert for_a_person("# Plan\n\n## Summary\n\nOne paragraph.\n") is None


def test_split_for_a_person_keeps_the_text_around_the_section() -> None:
    text = "Body.\n\n## For a person\n\n- Enable it.\n\n## Notes\n\nMore."

    assert split_for_a_person(text) == (
        "Body.\n\n## Notes\n\nMore.",
        "## For a person\n\n- Enable it.",
    )
    assert split_for_a_person(" Body. ") == ("Body.", None)
