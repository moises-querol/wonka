"""Deliveries about the sub-issues Wonka filed for a split's pieces."""

from __future__ import annotations

from collections import Counter
from typing import Any

import pytest
from deliveries import ISSUE, REPOSITORY
from fake_github import FakeGitHub
from helpers import SPLIT
from split_fixtures import write_log

from wonka.git import IssueReference, LabelledIssue, PullRequest
from wonka.plan.sections import with_filed_piece
from wonka.serve.events import Router
from wonka.settings import workspace_store
from wonka.store import Store
from wonka.work.in_review import issues_in_review

PARSER = IssueReference("acme", "widgets", 100)
COMMAND = IssueReference("acme", "widgets", 101)


@pytest.fixture
def router(github: FakeGitHub) -> Router:
    """Issue 42 is split into the parser, #100, and the command after it, #101."""
    plan = with_filed_piece(SPLIT, "Add the parser", "acme/widgets#100")
    plan = with_filed_piece(plan, "Add the command", "acme/widgets#101")
    store = workspace_store()
    store.save_plan(ISSUE, plan)
    for piece in (PARSER, COMMAND):
        store.set_parent(piece, ISSUE)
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


def test_a_sub_issue_s_closed_pull_request_steps_only_the_sub_issue(
    router: Router,
) -> None:
    payload = {
        "repository": REPOSITORY,
        "action": "closed",
        "pull_request": {"head": {"ref": "wonka/100-x"}},
    }

    # Its step records the ending; the merge's issue close starts the parent.
    assert router.route("pull_request", payload) == [PARSER]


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


def test_a_delivery_reads_only_the_plan_of_the_split_it_concerns_once(
    router: Router, github: FakeGitHub, monkeypatch: pytest.MonkeyPatch
) -> None:
    others = [IssueReference("acme", "widgets", number) for number in (7, 8)]
    store = workspace_store()
    for reference in others:
        store.save_plan(reference, "## Summary\nDo it.\n")
    pushed = Router(github, "wonka", "wonka/", None, lambda slug: [*others, PARSER])  # type: ignore[arg-type]
    reads: Counter[int] = Counter()
    read_plan = type(store).plan

    def counted(self: Store, issue: IssueReference) -> str | None:
        reads[issue.number] += 1
        return read_plan(self, issue)

    monkeypatch.setattr(type(store), "plan", counted)
    payload = {"repository": REPOSITORY, "ref": "refs/heads/main"}

    assert pushed.route("push", payload) == [*others, PARSER, ISSUE]
    # Neither other issue was filed by a split, so their plans stay unread.
    assert reads == {42: 1}
