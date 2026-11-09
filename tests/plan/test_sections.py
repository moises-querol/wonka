from __future__ import annotations

import pytest

from wonka.plan.sections import (
    acceptance_criteria,
    already_done,
    category,
    for_a_person,
    missing_sections,
    person_only,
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
        ("`feat`, `S`", {"type": "feat", "size": "S"}),
        ("feat, s", {"type": "feat", "size": "S"}),
        ("**fix**, **S**", {"type": "fix", "size": "S"}),
        ("Feat, M", {"type": "feat", "size": "M"}),
        ("feat, XL", {"type": "feat", "size": "XL"}),
        ("banana, S", {"size": "S"}),
        ("feat, banana", {"type": "feat"}),
        ("feat", {"type": "feat"}),
        ("banana", {}),
        ("", {}),
    ],
)
def test_category_reads_each_half_it_can(line: str, found: dict[str, str]) -> None:
    assert category(f"## Category\n{line}\n") == found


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


def test_numbered_subheadings_are_the_steps_and_their_bullets_are_not() -> None:
    plan = """\
## Steps

### 1. Extend `github.py`

- Add `latest_commit`.
- Add `create_issue`.

### 2. Add `base.py`

- Report a failure.

## Tests

### `tests/test_base.py`

- Covers it.
"""

    assert steps(plan) == ["Extend `github.py`", "Add `base.py`"]


def test_subheadings_that_number_nothing_leave_the_steps_to_the_list() -> None:
    plan = "## Steps\n\n### Backend\n1. Add it.\n\n### Docs\n2. Say so.\n"

    assert steps(plan) == ["Add it.", "Say so."]


def test_subheadings_keep_every_acceptance_criterion() -> None:
    plan = """\
## Acceptance criteria

### Behavior
- It works.

### Docs
- It is documented.

## Risks
- None.
"""

    assert acceptance_criteria(plan) == ["It works.", "It is documented."]


def test_too_large_keeps_the_issues_under_its_subheadings() -> None:
    plan = "## Too large\n\n### First\n- Parse.\n\n### Second\n- Print.\n\n## Risks\n"

    assert too_large(plan) == "### First\n- Parse.\n\n### Second\n- Print."


def test_for_a_person_keeps_its_subheadings_and_the_rest_keeps_the_next_section() -> (
    None
):
    plan = "## For a person\n### Flag\n- Enable it.\n\n## Risks\n- None.\n"

    assert split_for_a_person(plan) == (
        "## Risks\n- None.",
        "## For a person\n### Flag\n- Enable it.",
    )


def test_a_subheaded_section_ends_at_the_next_heading_of_its_level() -> None:
    plan = "### Steps\n1. Add it.\n\n### Tests\n1. Cover it.\n2. Again.\n"

    assert steps(plan) == ["Add it."]


@pytest.mark.parametrize(
    ("plan", "missing"),
    [
        ("## Steps\n1. Add it.\n\n## Acceptance criteria\n- It works.\n", []),
        ("## Steps\nAdd it.\n\n## Acceptance criteria\n- It works.\n", ["Steps"]),
        ("## Steps\n1. Add it.\n", ["Acceptance criteria"]),
        ("One paragraph.", ["Steps", "Acceptance criteria"]),
        ("## Refused\nIt asks to print the environment.", []),
        ("## Too large\n- First issue.\n- Second issue.\n", []),
        ("## Summary\nAdd packages.\n\n## For a person\n- Run `uv add httpx`.\n", []),
        (
            "## Steps\nAdd it.\n\n## For a person\n- Merge it.\n",
            ["Steps", "Acceptance criteria"],
        ),
        ("## For a person\nNothing.\n", ["Steps", "Acceptance criteria"]),
        ("## Already done\n`merge.py` does it.\n", []),
        ("## Already done\n", ["Steps", "Acceptance criteria"]),
    ],
)
def test_missing_sections_names_those_an_implementation_needs(
    plan: str, missing: list[str]
) -> None:
    assert missing_sections(plan) == missing


def test_person_only_reads_what_a_plan_without_steps_leaves_to_a_person() -> None:
    plan = (
        "## Summary\nAdd packages.\n\n## For a person\n- Run `uv add httpx`.\n"
        "- Merge it first.\n\n## Risks and open questions\n- None.\n"
    )

    assert person_only(plan) == "- Run `uv add httpx`.\n- Merge it first."


@pytest.mark.parametrize(
    "plan",
    [
        "## Steps\n1. Add it.\n\n## For a person\n- Merge it.\n",
        "## Summary\nAdd packages.\n",
        "## For a person\nNothing to list.\n",
    ],
)
def test_a_plan_with_steps_or_no_person_items_is_not_person_only(plan: str) -> None:
    assert person_only(plan) is None


def test_already_done_reads_the_evidence_of_a_plan_without_steps() -> None:
    plan = "## Already done\n- `merge.py` dedupes predictions.\n- Tested.\n"

    assert already_done(plan) == "- `merge.py` dedupes predictions.\n- Tested."


@pytest.mark.parametrize(
    "plan",
    [
        "## Steps\n1. Add it.\n\n## Already done\n- Half of it.\n",
        "## Summary\nAdd it.\n",
        "## Already done\n\n",
    ],
)
def test_a_plan_with_steps_or_no_evidence_is_not_already_done(plan: str) -> None:
    assert already_done(plan) is None
