"""Deliveries about the sub-issues Wonka filed for a split's pieces."""

from __future__ import annotations

from collections import Counter
from pathlib import Path
from typing import Any

import pytest
from deliveries import ISSUE, REPOSITORY
from fake_github import FakeGitHub
from helpers import SPLIT
from split_fixtures import write_log

from wonka.git import IssueReference, LabelledIssue, PullRequest
from wonka.plan.sections import with_filed_piece
from wonka.serve.events import Router
from wonka.settings import workspace_root
from wonka.work.command import issues_in_review
from wonka.workspace.issue import IssueWorkspace

PARSER = IssueReference("acme", "widgets", 100)
COMMAND = IssueReference("acme", "widgets", 101)


@pytest.fixture
def router(github: FakeGitHub) -> Router:
    """Issue 42 is split into the parser, #100, and the command after it, #101."""
    plan = with_filed_piece(SPLIT, "Add the parser", "acme/widgets#100")
    plan = with_filed_piece(plan, "Add the command", "acme/widgets#101")
    workspace = IssueWorkspace.for_issue(workspace_root(), ISSUE)
    workspace.root.mkdir(parents=True)
    workspace.plan.write_text(plan, encoding="utf-8")
    return Router(github, "wonka", "wonka/", None, lambda slug: [])  # type: ignore[arg-type]


def _issue(number: int, action: str = "created", **extra: Any) -> dict[str, Any]:
    return {
        "repository": REPOSITORY,
        "action": action,
        "issue": {"number": number, "labels": []},
        **extra,
    }


def test_a_comment_on_a_sub_issue_counts_as_one_on_a_labelled_issue(
    router: Router,
) -> None:
    assert router.route("issue_comment", _issue(100)) == [PARSER]
    # The parent's step does not follow a comment, which may cancel only its own.
    assert router.route("issue_comment", _issue(7)) == []


def test_a_new_sub_issue_starts_once_it_is_one(router: Router) -> None:
    payload = {
        "repository": REPOSITORY,
        "action": "sub_issue_added",
        "sub_issue": {"number": 100},
        "sub_issue_repo": {"full_name": "acme/widgets"},
    }

    assert router.route("sub_issues", payload) == [PARSER, ISSUE]
    other = {**payload, "sub_issue": {"number": 7}}
    assert router.route("sub_issues", other) == []
    removed = {**payload, "action": "sub_issue_removed"}
    assert router.route("sub_issues", removed) == []


def test_a_closed_sub_issue_starts_its_parent_and_the_pieces_after_it(
    router: Router,
) -> None:
    assert router.route("issues", _issue(100, "closed")) == [COMMAND, ISSUE]
    assert router.route("issues", _issue(101, "closed")) == [ISSUE]
    assert router.route("issues", _issue(7, "closed")) == []


def test_a_sub_issue_s_checks_start_it_and_then_its_parent(
    router: Router, github: FakeGitHub
) -> None:
    write_log(PARSER, "acme/widgets")
    payload = {
        "repository": REPOSITORY,
        "action": "completed",
        "check_suite": {
            "head_sha": "abc",
            "pull_requests": [{"head": {"ref": "wonka/100-x", "sha": "abc"}}],
        },
    }

    assert router.route("check_suite", payload) == [PARSER, ISSUE]


def test_a_sub_issue_with_an_open_pull_request_is_in_review(
    router: Router, github: FakeGitHub
) -> None:
    for reference in (ISSUE, PARSER):
        write_log(reference, "acme/widgets")
    github.labelled = [LabelledIssue(ISSUE)]
    github.open_pull_requests = [
        PullRequest(7, "https://github.com/acme/widgets/pull/7", branch="wonka/42-x"),
        PullRequest(8, "https://github.com/acme/widgets/pull/8", branch="wonka/100-y"),
        PullRequest(9, "https://github.com/acme/widgets/pull/9", branch="wonka/9-z"),
    ]

    assert issues_in_review(github, "acme/widgets") == [ISSUE, PARSER]  # type: ignore[arg-type]


def test_a_delivery_reads_each_plan_once_for_every_issue_it_concerns(
    router: Router, github: FakeGitHub, monkeypatch: pytest.MonkeyPatch
) -> None:
    others = [IssueReference("acme", "widgets", number) for number in (7, 8)]
    for reference in others:
        workspace = IssueWorkspace.for_issue(workspace_root(), reference)
        workspace.root.mkdir(parents=True)
        workspace.plan.write_text("## Summary\nDo it.\n", encoding="utf-8")
    pushed = Router(github, "wonka", "wonka/", None, lambda slug: [*others, PARSER])  # type: ignore[arg-type]
    reads: Counter[str] = Counter()
    read_text = Path.read_text

    def counted(path: Path, *args: Any, **kwargs: Any) -> str:
        if path.name == "plan.md":
            reads[str(path.parent.name)] += 1
        return read_text(path, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", counted)
    payload = {"repository": REPOSITORY, "ref": "refs/heads/main"}

    assert pushed.route("push", payload) == [*others, PARSER, ISSUE]
    assert reads == {"7": 1, "8": 1, "42": 1}
