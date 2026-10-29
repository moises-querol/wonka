from __future__ import annotations

import pytest

from wonka.plan.sections import (
    acceptance_criteria,
    for_a_person,
    refusal,
    split_for_a_person,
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
