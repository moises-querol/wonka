"""The branch and pull request of a piece of a split Wonka filed as a sub-issue."""

from __future__ import annotations

from pathlib import Path

from fake_github import FakeGitHub
from helpers import FakeAgentRuns, read_log, verdict, writes
from split_fixtures import COMMAND, DOCS, file_split, write_log
from split_fixtures import PARENT as PARENT_OF_SPLIT

from wonka import cli
from wonka.apply.split_links import (
    SIBLINGS_NOTE,
    Sibling,
    SplitLinks,
    split_links,
    with_split_links,
)
from wonka.git import IssueReference

PARENT = IssueReference("acme", "widgets", 5)
SIBLING = IssueReference("acme", "widgets", 43)
SIBLING_PR = "https://github.com/acme/widgets/pull/3"


def _split_issue_42() -> None:
    """Make the planned issue #42 the first of two pieces of #5 in acme/widgets."""
    pieces = "".join(
        f"### {title} (acme/widgets#{number})\nRepository: acme/widgets\n"
        "Scope: Do it.\nAcceptance criteria:\n- It works.\nAgreements: None\n\n"
        for title, number in (("Add the parser", 42), ("Add the command", 43))
    )
    parent = write_log(PARENT, "acme/widgets", "Ship the tool")
    parent.store.save_plan(parent.issue, f"## Split\n\n{pieces}")
    for number in (42, 43):
        parent.store.set_parent(IssueReference("acme", "widgets", number), PARENT)
    pull_request = {"number": 3, "url": SIBLING_PR}
    write_log(SIBLING, "acme/widgets", pull_request=pull_request)


def test_a_piece_works_on_its_parent_s_branch_and_names_its_split(
    plan: Path, agent_runs: FakeAgentRuns, github: FakeGitHub
) -> None:
    _split_issue_42()
    # The writer closes the parent too, which merging one piece must not do.
    agent_runs.model.answers["pull_request.md"] = (
        "feat: add the parser\n\nBody.\n\nCloses #42\nCloses #5"
    )
    agent_runs.script = [writes("feature.py"), verdict()]

    assert cli.main(["apply", str(plan)]) == 0

    branch = "wonka/acme/widgets/5-1-ship-the-tool"
    assert read_log(plan)["branch"] == branch
    created = github.created[0]
    assert created["branch"] == branch
    body = str(created["body"])
    assert "Closes #42" in body
    assert "Part of #5" in body
    assert "Closes #5" not in body
    assert f"{SIBLINGS_NOTE}\n\n- #43 Add the command: {SIBLING_PR}" in body
    name, request = agent_runs.model.calls[0]
    assert name == "pull_request.md"
    assert "Issue #42 is one piece of the split of issue #5." in request


def _links(*siblings: Sibling) -> SplitLinks:
    url = "https://github.com/acme/tracker/issues/5"
    return SplitLinks("acme/tracker#5", ("acme/tracker#5", url), siblings)


def test_no_closing_keyword_for_the_parent_is_kept() -> None:
    body = (
        "Fixes: acme/tracker#5\nresolves https://github.com/acme/tracker/issues/5\n"
        "Closes acme/tracker#50\nCloses #10"
    )

    assert with_split_links(body, _links()) == (
        "Part of acme/tracker#5\nPart of acme/tracker#5\n"
        "Closes acme/tracker#50\nCloses #10"
    )


def test_part_of_is_added_once_and_without_siblings_none_are_listed() -> None:
    assert with_split_links("Body.\n\nCloses #10", _links()) == (
        "Body.\n\nCloses #10\n\nPart of acme/tracker#5"
    )
    assert with_split_links("Part of acme/tracker#5", _links()) == (
        "Part of acme/tracker#5"
    )


def test_only_the_siblings_with_a_pull_request_are_listed() -> None:
    file_split()
    pull_request = {"number": 3, "url": SIBLING_PR}
    write_log(COMMAND, "acme/gadgets", pull_request=pull_request)

    links = split_links(DOCS, "acme/gadgets")

    assert links is not None
    assert links.parent == "acme/tracker#5"
    assert links.siblings == (
        Sibling("acme/tracker#11", "Add the command", SIBLING_PR),
    )
    assert split_links(PARENT_OF_SPLIT, "acme/tracker") is None
