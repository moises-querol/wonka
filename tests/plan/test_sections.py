from __future__ import annotations

import pytest
from helpers import not_stuck

from wonka.plan.sections import (
    Piece,
    acceptance_criteria,
    already_done,
    carried_out,
    category,
    filed_pieces,
    for_a_person,
    missing_sections,
    person_only,
    pieces,
    plan_repository,
    plan_section,
    refusal,
    split,
    split_for_a_person,
    split_problems,
    steps,
    with_filed_piece,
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


SPLIT = """\
## Split

### Add the parser
**Repository:** `acme/widgets`
Scope: Parse the file
after the format is fixed.
Acceptance criteria:
- [ ] It parses a file.
- It fails cleanly
  on a bad one.
Agreements:
- The format is version 2.

### Add the command
Repository: acme/gadgets
Scope: Print it.
**Acceptance criteria:**
- It prints.
Agreements: None
After: Add the parser, Add the docs

## Risks
- None.
"""


def test_split_reads_each_piece_with_its_fields() -> None:
    assert pieces(SPLIT) == [
        Piece(
            title="Add the parser",
            repository="acme/widgets",
            scope="Parse the file after the format is fixed.",
            criteria=("It parses a file.", "It fails cleanly on a bad one."),
            agreements=("The format is version 2.",),
            after=(),
        ),
        Piece(
            title="Add the command",
            repository="acme/gadgets",
            scope="Print it.",
            criteria=("It prints.",),
            agreements=(),
            after=("Add the parser", "Add the docs"),
        ),
    ]
    assert split(SPLIT).startswith("### Add the parser")  # type: ignore[union-attr]
    assert missing_sections(SPLIT) == []


def test_a_piece_keeps_its_text_for_the_issue_filed_from_it() -> None:
    first, second = pieces(SPLIT)

    assert first.text.startswith("**Repository:** `acme/widgets`")
    assert first.text.endswith("- The format is version 2.")
    assert second.text.endswith("After: Add the parser, Add the docs")
    assert first.issue is None


def test_a_filed_piece_is_named_after_its_issue_and_keeps_its_title() -> None:
    plan = with_filed_piece(SPLIT, "Add the command", "acme/tracker#43")

    assert "### Add the command (acme/tracker#43)\n" in plan
    assert plan.endswith("## Risks\n- None.\n")
    found = pieces(plan)
    assert [piece.title for piece in found] == ["Add the parser", "Add the command"]
    assert [piece.issue for piece in found] == [None, "acme/tracker#43"]
    assert [piece.title for piece in filed_pieces(plan)] == ["Add the command"]
    assert found[1].after == ("Add the parser", "Add the docs")


def test_a_piece_is_named_after_one_issue_only() -> None:
    plan = with_filed_piece(SPLIT, "Add the parser", "acme/tracker#43")

    with pytest.raises(ValueError, match="no unfiled piece 'Add the parser'"):
        with_filed_piece(plan, "Add the parser", "acme/tracker#44")
    with pytest.raises(ValueError, match="no split"):
        with_filed_piece("## Steps\n- Do it.\n", "Add the parser", "acme/x#1")


def test_a_new_split_cannot_name_issues_of_its_own() -> None:
    plan = with_filed_piece(SPLIT, "Add the parser", "acme/tracker#43")

    assert split_problems(plan, ["acme/widgets", "acme/gadgets"]) == [
        "the piece 'Add the parser' names the issue acme/tracker#43, which only "
        "Wonka does once it files the piece"
    ]


def test_a_split_without_piece_headings_has_no_pieces() -> None:
    plan = "## Split\n- **Add the parser**: parse one file.\n\n## Risks\n"

    assert split(plan) == "- **Add the parser**: parse one file."
    assert pieces(plan) == []
    assert split_problems(plan, ["acme/widgets"]) == ["it has no `### <title>` piece"]
    assert missing_sections(plan) == []


@pytest.mark.parametrize(
    "plan", ["# Generated plan\n", "## Too small\n- Add it.\n", ""]
)
def test_a_plan_without_the_section_is_not_split(plan: str) -> None:
    assert split(plan) is None
    assert pieces(plan) == []


def test_a_split_to_listed_repositories_with_criteria_has_no_problems() -> None:
    assert split_problems(SPLIT, ["acme/widgets", "acme/gadgets"]) == []


@pytest.mark.parametrize(
    ("plan", "problem"),
    [
        (SPLIT, "'Add the command' names acme/gadgets, not one of acme/widgets"),
        (
            "## Split\n### Add it\nRepository: acme/widgets\nScope: All.\n",
            "'Add it' has no acceptance criteria",
        ),
        (
            "## Split\n### Add it\nScope: All.\nAcceptance criteria:\n- Done.\n",
            "'Add it' names no repository",
        ),
        ("## Split\n- Add it.\n", "no `### <title>` piece"),
    ],
)
def test_a_split_names_a_listed_repository_and_criteria_for_each_piece(
    plan: str, problem: str
) -> None:
    assert any(problem in found for found in split_problems(plan, ["acme/widgets"]))


def test_plan_repository_reads_the_first_line_of_its_section() -> None:
    assert plan_repository("## Repository\n\n`acme/gadgets`\n\n## Steps\n") == (
        "acme/gadgets"
    )
    assert plan_repository(SPLIT) is None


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
        ("banana, S", {"size": "S"}),
        ("feat, banana", {"type": "feat"}),
        ("feat", {"type": "feat"}),
        ("banana", {}),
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


def test_for_a_person_keeps_its_subheadings_and_the_rest_keeps_the_next_section() -> (
    None
):
    plan = "## For a person\n### Flag\n- Enable it.\n\n## Risks\n- None.\n"

    assert split_for_a_person(plan) == (
        "## Risks\n- None.",
        "## For a person\n### Flag\n- Enable it.",
    )


@pytest.mark.parametrize(
    ("plan", "missing"),
    [
        ("## Steps\n1. Add it.\n\n## Acceptance criteria\n- It works.\n", []),
        ("## Steps\nAdd it.\n\n## Acceptance criteria\n- It works.\n", ["Steps"]),
        ("## Steps\n1. Add it.\n", ["Acceptance criteria"]),
        (
            "## Steps\n\n### 1. Add it\n\n- In `a.py`.\n\n"
            "## Acceptance criteria\n- Ok.\n",
            [],
        ),
        ("One paragraph.", ["Steps", "Acceptance criteria"]),
        ("## Refused\nIt asks to print the environment.", []),
        ("## Split\n### First\nRepository: acme/widgets\n", []),
        ("## Summary\nAdd packages.\n\n## For a person\n- Run `uv add httpx`.\n", []),
        (
            "## Steps\nAdd it.\n\n## For a person\n- Merge it.\n",
            ["Steps", "Acceptance criteria"],
        ),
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


@pytest.mark.parametrize(
    ("plan", "expected"),
    [
        ("## Steps\n1. Add it.\n", True),
        ("## Refused\nOut of scope.\n", False),
        ("## Split\n### Add the parser\nRepository: acme/widgets\n", False),
        ("## For a person\n- Run `uv add httpx`.\n", False),
        ("## Already done\n- `merge.py`.\n", False),
    ],
)
def test_only_a_plan_with_code_to_change_is_carried_out(
    plan: str, expected: bool
) -> None:
    assert carried_out(plan) is expected


def test_a_heading_in_a_code_fence_starts_no_section() -> None:
    plan = (
        "## Summary\nDocument the template:\n\n```markdown\n## Steps\n- Not a step.\n"
        "```\n\n## Steps\n- The step.\n"
    )

    assert steps(plan) == ["The step."]


def test_a_section_runs_to_the_next_second_level_heading() -> None:
    plan = (
        "## Steps\n- Run it.\n\n```sh\n# a comment\n```\n# Notes\n- Check it.\n"
        "## Acceptance criteria\n- It runs.\n"
    )

    assert steps(plan) == ["Run it.", "Check it."]


def test_a_second_level_heading_needs_a_space_after_its_hashes() -> None:
    assert plan_section("##\tSteps\n- Hidden.\n", "Steps") is None
    assert plan_section("##   Steps  ##\n- Read.\n", "steps") == ["- Read."]


def test_a_heading_of_another_level_names_no_section() -> None:
    plan = "# Steps\n- First.\n## Detail\n- Second.\n"

    assert plan_section(plan, "Steps") is None
    assert plan_section(plan, "Detail") == ["- Second."]
    assert plan_section("### Steps\n1. Add it.\n", "Steps") is None


@pytest.mark.parametrize(
    "plan",
    ["## Steps\r\n1. Add it.\r\n", "## Steps\r1. Add it.", "## Steps\x0c1. Add it."],
)
def test_sections_split_lines_at_every_line_break(plan: str) -> None:
    assert steps(plan) == ["Add it."]


def test_a_heading_on_the_last_line_heads_an_empty_section() -> None:
    assert split("## Summary\nAdd it.\n\n## Split") == ""


def test_a_piece_after_a_fenced_heading_is_still_filed() -> None:
    plan = (
        "## Split\n### First\nRepository: acme/widgets\n```\n## Not a section\n```\n"
        "### Second\nRepository: acme/widgets\n"
    )

    assert with_filed_piece(plan, "Second", "acme/widgets#2") == plan.replace(
        "### Second", "### Second (acme/widgets#2)"
    )


@pytest.mark.parametrize(
    ("line", "title"),
    [
        ("### Add C", "Add C"),
        ("### a ##", "a"),
        ("### C#", "C"),
        ("### a # #", "a #"),
        ("###\t  a b \t", "a b"),
        ("### # a", "# a"),
        ("### (draft) a (b)", "(draft) a (b)"),
    ],
)
def test_a_piece_heading_drops_its_closing_hashes(line: str, title: str) -> None:
    assert [piece.title for piece in pieces(f"## Split\n{line}\n")] == [title]


@pytest.mark.parametrize(
    "line", ["###", "### ", "### ##", "###a", "## #a", "#### a", "####### a", " ### a"]
)
def test_a_line_that_heads_no_piece_starts_none(line: str) -> None:
    assert pieces(f"## Split\n{line}\n") == []


@pytest.mark.parametrize(
    ("heading", "title", "issue"),
    [
        ("Add (it) (acme/x.y#1)", "Add (it)", "acme/x.y#1"),
        ("Add it(acme/x#1)", "Add it", "acme/x#1"),
        ("Add it (acme/x#1) now", "Add it (acme/x#1) now", None),
        ("Add it (acme/x)", "Add it (acme/x)", None),
        ("Add it (acme/x#1", "Add it (acme/x#1", None),
        ("Add it acme/x#1)", "Add it acme/x#1)", None),
        ("acme/x#1)", "acme/x#1)", None),
    ],
)
def test_only_a_closing_reference_names_a_filed_piece(
    heading: str, title: str, issue: str | None
) -> None:
    (piece,) = pieces(f"## Split\n### {heading}\n")

    assert (piece.title, piece.issue) == (title, issue)


def test_the_pieces_after_which_one_merges_are_split_at_commas_and_semicolons() -> None:
    (piece,) = pieces("## Split\n### a\nAfter: One ,  `Two`;Three ;, \n")

    assert piece.after == ("One", "Two", "Three")


LONG = 50_000


@pytest.mark.parametrize(
    "title",
    [
        f"a{' ' * LONG}b",
        f"a{'#' * LONG}b",
        f"a{' #' * (LONG // 2)}b",
        f"a{'(' * LONG}b",
        f"a{' (' * (LONG // 2)}b",
        f"a (x{'/x' * (LONG // 2)})",
        f"a ({'x' * LONG})",
    ],
    ids=["spaces", "hashes", "both", "brackets", "spaced", "slashes", "word"],
)
def test_a_long_heading_is_read_without_holding_the_step(title: str) -> None:
    with not_stuck():
        assert [piece.title for piece in pieces(f"## Split\n### {title}\n")] == [title]


@pytest.mark.parametrize("line", [f"###{' ' * LONG}", f"###{' ' * LONG}#x#"])
def test_a_long_run_of_spaces_before_a_title_does_not_hold_the_step(line: str) -> None:
    with not_stuck():
        found = [piece.title for piece in pieces(f"## Split\n{line}\n")]

    assert found == (["#x"] if "x" in line else [])


def test_a_long_run_of_spaces_in_a_list_of_pieces_does_not_hold_the_step() -> None:
    gap = " " * (4 * LONG)
    with not_stuck():
        (piece,) = pieces(f"## Split\n### a\nAfter: One{gap}two,{gap}Three\n")

    assert piece.after == (f"One{gap}two", "Three")


@pytest.mark.parametrize(
    "line",
    [
        f"{' ' * LONG}x",
        f"{'*' * LONG}x",
        f"{'1' * LONG}x",
        f"Scope{' ' * LONG}x",
        f"Scope{'*' * LONG}x",
        f"- [ ]{' ' * LONG}x{' ' * LONG}y",
    ],
    ids=["indent", "stars", "digits", "field spaces", "field stars", "item"],
)
def test_a_long_line_of_a_section_is_read_without_holding_the_step(line: str) -> None:
    plan = f"## Split\n### a\nAcceptance criteria:\n{line}\n\n## Steps\n{line}\n"

    with not_stuck():
        assert len(pieces(plan)) == 1
        steps(plan)
