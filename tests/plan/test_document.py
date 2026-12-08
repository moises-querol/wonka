"""A plan's Markdown as the JSON document the store keeps, and back."""

from __future__ import annotations

import json
import random

import pytest

from wonka.plan.document import (
    PlanDocument,
    PlanSection,
    decode_plan,
    encode_plan,
    parse_plan,
)

PLAN = (
    "I have enough context. Here is the plan.\n\n"
    "## Summary\n\nAdd Google sign-in.\n\n"
    "## Steps\n\n### 1. Add the client\n\nIn `web/src/api/client.ts`:\n\n"
    "```python\n## not a heading\nprint('hi')\n```\n\n"
    "## Acceptance criteria\n\n- [ ] Sign-in works.\n"
)


def _sections(markdown: str) -> list[tuple[str, str]]:
    return [
        (section["title"], section["body"])
        for section in json.loads(encode_plan(markdown))["sections"]
    ]


def test_a_plan_is_split_at_its_second_level_headings() -> None:
    document = json.loads(encode_plan(PLAN))

    assert document["version"] == 1
    assert document["preamble"] == "I have enough context. Here is the plan.\n\n"
    assert [section["title"] for section in document["sections"]] == [
        "Summary",
        "Steps",
        "Acceptance criteria",
    ]
    assert document["sections"][0]["body"] == "\nAdd Google sign-in.\n\n"
    assert "### 1. Add the client" in document["sections"][1]["body"]
    assert "## not a heading" in document["sections"][1]["body"]


def test_a_plan_parses_into_its_preamble_and_sections() -> None:
    document = parse_plan(PLAN)

    assert document.preamble == "I have enough context. Here is the plan.\n\n"
    assert document.sections[0] == PlanSection("Summary", "\nAdd Google sign-in.\n\n")
    assert [section.title for section in document.sections] == [
        "Summary",
        "Steps",
        "Acceptance criteria",
    ]
    assert document.render() == PLAN


def test_the_json_document_holds_the_parsed_sections() -> None:
    document = parse_plan(PLAN)

    assert json.loads(encode_plan(PLAN)) == {
        "version": 1,
        "preamble": document.preamble,
        "sections": [
            {"title": section.title, "body": section.body}
            for section in document.sections
        ],
    }


def test_a_document_renders_its_sections_after_its_preamble() -> None:
    document = PlanDocument("Intro\n", (PlanSection("A", "x\n"), PlanSection("B", "")))

    assert document.render() == "Intro\n## A\nx\n## B\n"


def test_a_refused_plan_is_one_section() -> None:
    assert json.loads(encode_plan("## Refused\nIt is out of scope.")) == {
        "version": 1,
        "preamble": "",
        "sections": [{"title": "Refused", "body": "It is out of scope."}],
    }


@pytest.mark.parametrize(
    ("markdown", "sections"),
    [
        ("```\n## Inside\n```\n## Outside\n", [("Outside", "")]),
        ("~~~~\n## Inside\n~~~\n## Still inside\n~~~~\n", []),
        ("```\n## Inside\n~~~\n## Still inside\n", []),
        ("   ```\n## Inside\n   ```\n## Outside\nx", [("Outside", "x")]),
        ("```sh\n``` not a close\n## Inside\n```\n", []),
        ("    ## Indented\n#### Deeper\n##Tight\n", []),
        ("## Last line without a break", []),
        ("## \n", [("", "")]),
    ],
)
def test_only_whole_heading_lines_outside_fences_start_a_section(
    markdown: str, sections: list[tuple[str, str]]
) -> None:
    assert _sections(markdown) == sections
    assert decode_plan(encode_plan(markdown)) == markdown


@pytest.mark.parametrize(
    "markdown",
    [
        "",
        "\n",
        "No headings at all.",
        "No headings, a trailing break.\n",
        "Preamble first.\n\n## Summary\nbody",
        "## Refused\nsentence",
        "## Summary\n### Detail\n#### Deeper\n",
        "## Summary\n\n\n\n",
        "## Summary\r\nWindows line\r\n## Steps\r\n1. a\r\n",
        "## One\n## Two\n## Three",
        "trailing spaces   \n## Title with spaces  \n  body  ",
        "ünïcode ✓\n## Ünïcode ✓\n\x00\u2028\x0b\x1c",
        PLAN,
    ],
)
def test_every_plan_reads_back_unchanged(markdown: str) -> None:
    assert decode_plan(encode_plan(markdown)) == markdown
    assert parse_plan(markdown).render() == markdown


def test_random_plans_read_back_unchanged() -> None:
    pieces = ["## ", "##", "###", "```", "~~~", " ", "x", "\n", "\r", "\r\n", "#"]
    generator = random.Random(1234)  # noqa: S311  (a fixed seed, no secret)
    for _ in range(2000):
        markdown = "".join(generator.choices(pieces, k=generator.randint(0, 40)))
        assert decode_plan(encode_plan(markdown)) == markdown, repr(markdown)


@pytest.mark.parametrize(
    ("text", "problem"),
    [
        ("## Summary", "not JSON"),
        ("[]", "not a document of version, preamble and sections"),
        ('{"version": 1, "sections": []}', "not a document of version"),
        ('{"version": 2, "preamble": "", "sections": []}', "unknown version 2"),
        ('{"version": true, "preamble": "", "sections": []}', "unknown version True"),
        ('{"version": 1, "preamble": 3, "sections": []}', "preamble is 3, not text"),
        ('{"version": 1, "preamble": "", "sections": {}}', "sections are {}, no list"),
        ('{"version": 1, "preamble": "", "sections": [{"title": "a"}]}', "section 0"),
        (
            '{"version": 1, "preamble": "", "sections": [{"title": null, "body": ""}]}',
            "section 0 title is None",
        ),
        (
            '{"version": 1, "preamble": "", "sections": '
            '[{"title": "a\\nb", "body": ""}]}',
            "has a line break",
        ),
    ],
)
def test_a_document_that_is_no_plan_is_refused(text: str, problem: str) -> None:
    with pytest.raises(ValueError, match=problem):
        decode_plan(text)
