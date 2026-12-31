"""The branches of a split's pieces, named after the parent, and their routing."""

from __future__ import annotations

from typing import Any

import pytest
from fake_github import FakeGitHub
from split_fixtures import (
    COMMAND,
    DOCS,
    PARENT,
    PARSER,
    file_split,
    split_plan,
    write_log,
)

from wonka import cli
from wonka.git import DEFAULT_HOST, IssueReference, LabelledIssue, PullRequest
from wonka.serve.events import Router
from wonka.settings import workspace_store
from wonka.store.sqlite import SQLiteStore
from wonka.targets import WorkspacePlans, branch_issue, branch_naming, filed_piece
from wonka.work.in_review import issues_in_review

OTHER_SPLIT = IssueReference("acme", "tracker", 6)
GADGETS = {"full_name": "acme/gadgets", "default_branch": "main"}
WIDGETS = {"full_name": "acme/widgets", "default_branch": "main"}


@pytest.mark.parametrize(
    ("issue", "slug", "stem"),
    [
        # Alone in its repository, a piece carries no number.
        (PARSER, "acme/widgets", "wonka/acme/tracker/5-"),
        # Pieces that share one are numbered in the split's order.
        (COMMAND, "acme/gadgets", "wonka/acme/tracker/5-1-"),
        (DOCS, "acme/gadgets", "wonka/acme/tracker/5-2-"),
    ],
)
def test_a_piece_s_branch_is_named_after_its_parent(
    issue: IssueReference, slug: str, stem: str
) -> None:
    file_split()

    assert branch_naming("wonka/", issue, slug, "Its own title") == (
        stem,
        "Ship the tool",
    )


def test_a_piece_not_filed_yet_still_counts_for_the_numbers() -> None:
    file_split(docs_filed=False)

    assert branch_naming("wonka/", COMMAND, "acme/gadgets", "x")[0] == (
        "wonka/acme/tracker/5-1-"
    )


def test_an_issue_outside_a_split_keeps_its_own_branch() -> None:
    file_split()

    assert branch_naming("wonka/", PARENT, "acme/tracker", "Ship it") == (
        "wonka/5-",
        "Ship it",
    )
    other = IssueReference("acme", "tracker", 6)
    assert branch_naming("wonka/", other, "acme/widgets", "Other") == (
        "wonka/acme/tracker/6-",
        "Other",
    )


def _reads(monkeypatch: pytest.MonkeyPatch) -> list[tuple[object, ...]]:
    """Every listing of issues and read of a log or plan the store makes."""
    calls: list[tuple[object, ...]] = []
    for name in ("issues", "log", "plan"):
        real = getattr(SQLiteStore, name)

        def spy(
            self: SQLiteStore, *args: object, _name: str = name, _real: Any = real
        ) -> object:
            calls.append((_name, *args))
            return _real(self, *args)

        monkeypatch.setattr(SQLiteStore, name, spy)
    return calls


def test_a_piece_s_split_is_found_from_its_parent_alone(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    file_split()
    workspace_store().save_plan(OTHER_SPLIT, split_plan())
    reads = _reads(monkeypatch)

    filed = filed_piece(COMMAND)

    assert filed is not None
    assert (filed.parent, filed.piece.title) == (PARENT, "Add the command")
    assert reads == [("plan", PARENT)]


def test_an_issue_filed_by_no_split_reads_no_plan(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    file_split()
    reads = _reads(monkeypatch)

    assert filed_piece(PARENT) is None
    assert filed_piece(IssueReference("acme", "widgets", 99)) is None
    assert reads == []


def test_the_pieces_of_one_split_read_its_plan_once() -> None:
    file_split()
    plans = WorkspacePlans()

    found = [plans.filed_piece(piece) for piece in (PARSER, COMMAND, DOCS)]

    assert [each.piece.issue for each in found if each] == [
        "acme/tracker#10",
        "acme/tracker#11",
        "acme/tracker#12",
    ]


def test_a_sub_issue_its_parent_s_plan_does_not_name_is_no_piece() -> None:
    file_split()
    store = workspace_store()
    other = IssueReference("acme", "widgets", 99)
    store.set_parent(other, PARENT)
    # A plan that names a piece is not its parent unless the store says so.
    store.save_plan(OTHER_SPLIT, split_plan().replace("tracker#10", "widgets#98"))

    assert filed_piece(other) is None
    assert filed_piece(IssueReference("acme", "widgets", 98)) is None


@pytest.mark.parametrize(
    ("branch", "slug", "issue"),
    [
        ("wonka/acme/tracker/5-ship-the-tool", "acme/widgets", PARSER),
        ("wonka/acme/tracker/5-1-ship-the-tool", "acme/gadgets", COMMAND),
        ("wonka/acme/tracker/5-2-ship-the-tool", "acme/gadgets", DOCS),
        # A piece number that names no piece, or none where several share.
        ("wonka/acme/tracker/5-3-ship-the-tool", "acme/gadgets", None),
        ("wonka/acme/tracker/5-ship-the-tool", "acme/gadgets", None),
        # A repository the split sends nothing to keeps the parent's branches.
        ("wonka/acme/tracker/5-ship-the-tool", "acme/other", PARENT),
        # The parent's own branch in its repository stays the parent's.
        ("wonka/5-ship-the-tool", "acme/tracker", PARENT),
    ],
)
def test_a_piece_s_branch_leads_to_its_sub_issue(
    branch: str, slug: str, issue: IssueReference | None
) -> None:
    file_split()

    assert branch_issue("wonka/", branch, slug, DEFAULT_HOST) == issue


def test_a_branch_of_a_piece_not_filed_yet_leads_nowhere() -> None:
    file_split(docs_filed=False)

    branch = "wonka/acme/tracker/5-2-ship-the-tool"
    assert branch_issue("wonka/", branch, "acme/gadgets", DEFAULT_HOST) is None


def _router(github: FakeGitHub) -> Router:
    return Router(github, "wonka", "wonka/", None, lambda slug: [])  # type: ignore[arg-type]


def _review(repository: dict[str, str], branch: str) -> dict[str, Any]:
    return {
        "repository": repository,
        "action": "submitted",
        "pull_request": {"head": {"ref": branch}},
    }


def test_every_kind_of_delivery_on_a_piece_s_branch_reaches_only_its_sub_issue(
    github: FakeGitHub,
) -> None:
    file_split()
    router = _router(github)
    second = "wonka/acme/tracker/5-2-ship-the-tool"
    github.open_pull_requests = [
        PullRequest(3, "https://github.com/acme/gadgets/pull/3", branch=second)
    ]
    comment = {
        "repository": GADGETS,
        "action": "created",
        "issue": {"number": 3, "pull_request": {}, "labels": []},
    }
    suite = {
        "repository": GADGETS,
        "action": "completed",
        "check_suite": {
            "head_sha": "abc",
            "pull_requests": [{"head": {"ref": second, "sha": "abc"}}],
        },
    }
    status = {"repository": GADGETS, "state": "failure", "branches": [{"name": second}]}

    # A comment reaches the sub-issue alone; the other deliveries also its
    # parent, whose status comment follows its pieces.
    assert router.route("issue_comment", comment) == [DOCS]
    assert router.route("pull_request_review", _review(GADGETS, second)) == [
        DOCS,
        PARENT,
    ]
    assert router.route("check_suite", suite) == [DOCS, PARENT]
    assert router.route("status", status) == [DOCS, PARENT]
    # The same branch name in the other repository is the parser's.
    parser = "wonka/acme/tracker/5-ship-the-tool"
    assert router.route("pull_request_review", _review(WIDGETS, parser)) == [
        PARSER,
        PARENT,
    ]


def test_the_pull_request_limit_counts_each_piece_against_its_sub_issue(
    github: FakeGitHub,
) -> None:
    file_split()
    github.labelled = [LabelledIssue(PARENT)]
    github.open_pull_requests = [
        PullRequest(3, "https://github.com/acme/gadgets/pull/3", branch=branch)
        for branch in (
            "wonka/acme/tracker/5-1-ship-the-tool",
            "wonka/acme/tracker/5-2-ship-the-tool",
        )
    ]

    assert issues_in_review(github, "acme/gadgets") == [COMMAND, DOCS]  # type: ignore[arg-type]


def test_clean_records_each_piece_s_pull_request_against_its_own_sub_issue(
    github: FakeGitHub,
) -> None:
    file_split()
    pull_request = {"number": 3, "url": "https://github.com/acme/gadgets/pull/3"}
    command = write_log(COMMAND, "acme/gadgets", pull_request=pull_request)
    docs = write_log(DOCS, "acme/gadgets", pull_request={**pull_request, "number": 4})
    for workspace in (command, docs):
        workspace.repository.mkdir()
    github.pull_request_states[3] = "closed"
    github.pull_request_states[4] = "open"

    assert cli.main(["clean", "--purge"]) == 0

    assert not command.root.exists()
    assert docs.repository.exists()
    assert ("acme/gadgets", 4) in github.state_lookups
