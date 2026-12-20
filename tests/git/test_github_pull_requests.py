from __future__ import annotations

import json
import threading
from typing import Any

import pytest
from fake_github import FakeGh, api_comment

from wonka.bot import IDENTITY
from wonka.git import (
    GitHub,
    ReviewThread,
    UserAccount,
    github,
)

ACCOUNT = UserAccount(IDENTITY)


def test_pull_request_listing_reads_open_pull_requests(gh: FakeGh) -> None:
    gh.responses = {
        "repos/acme/widgets/pulls?state=open&per_page=100": json.dumps(
            [
                {
                    "number": 7,
                    "html_url": "https://github.com/acme/widgets/pull/7",
                    "head": {"ref": "wonka/42-add-a-feature", "sha": "abc"},
                }
            ]
        )
    }

    found = GitHub(ACCOUNT).pull_requests("acme/widgets")

    assert [(item.number, item.branch) for item in found] == [
        (7, "wonka/42-add-a-feature")
    ]
    assert "--paginate" in gh.calls[0]


def test_read_pull_request_reads_its_head_branch(gh: FakeGh) -> None:
    gh.responses = {
        "repos/acme/widgets/pulls/7": json.dumps(
            {
                "number": 7,
                "html_url": "https://github.com/acme/widgets/pull/7",
                "head": {"ref": "wonka/42-x", "sha": "abc"},
            }
        )
    }

    pull_request = GitHub(ACCOUNT).read_pull_request("acme/widgets", 7)

    assert (pull_request.branch, pull_request.head_commit) == ("wonka/42-x", "abc")
    assert pull_request.mergeable is None


@pytest.mark.parametrize(
    ("answer", "mergeable"), [(True, True), (False, False), ("yes", None)]
)
def test_read_pull_request_reads_whether_it_merges_cleanly(
    gh: FakeGh, answer: object, mergeable: bool | None
) -> None:
    gh.responses = {
        "repos/acme/widgets/pulls/7": json.dumps(
            {"number": 7, "html_url": "u", "mergeable": answer}
        )
    }

    assert GitHub(ACCOUNT).read_pull_request("acme/widgets", 7).mergeable is mergeable


def test_reply_in_thread_posts_to_the_comments_replies(gh: FakeGh) -> None:
    gh.responses = {"repos/acme/widgets/pulls/7/comments/5/replies": "{}"}

    GitHub(ACCOUNT).reply_in_thread("acme/widgets", 7, 5, "@done")

    call = gh.calls[0]
    assert call[call.index("--method") + 1] == "POST"
    assert json.loads(gh.inputs[0] or "") == {"body": "@done"}


def _threads_page(*threads: dict[str, Any]) -> str:
    return json.dumps(
        {"data": {"repository": {"pullRequest": {"reviewThreads": {"nodes": threads}}}}}
    )


def test_review_threads_reads_every_page_and_who_started_each(gh: FakeGh) -> None:
    def thread(name: str, resolved: bool, *authors: tuple[int, str]) -> dict:
        nodes = [
            {"databaseId": identifier, "author": {"__typename": kind}}
            for identifier, kind in authors
        ]
        return {"id": name, "isResolved": resolved, "comments": {"nodes": nodes}}

    gh.responses = {
        "graphql": _threads_page(thread("T1", False, (1, "User"), (3, "Bot")))
        + _threads_page(thread("T2", True, (2, "Bot")), thread("T3", False))
    }

    threads = GitHub(ACCOUNT).review_threads("acme/widgets", 7)

    assert threads == (
        ReviewThread("T1", False, False, frozenset({1, 3})),
        ReviewThread("T2", True, True, frozenset({2})),
        ReviewThread("T3", False, False, frozenset()),
    )
    call = gh.calls[0]
    assert "--paginate" in call
    assert "number=7" in call
    assert "owner=acme" in call


def test_resolve_thread_runs_the_resolve_mutation(gh: FakeGh) -> None:
    gh.responses = {"graphql": "{}"}

    GitHub(ACCOUNT).resolve_thread(
        "acme/widgets", ReviewThread("T1", False, False, frozenset())
    )

    call = gh.calls[0]
    assert "id=T1" in call
    assert any("resolveReviewThread" in argument for argument in call)


def test_find_pull_request_filters_by_branch(gh: FakeGh) -> None:
    gh.responses = {
        "repos/acme/widgets/pulls": json.dumps(
            [
                {
                    "number": 7,
                    "html_url": "https://github.com/p/7",
                    "draft": True,
                    "head": {"sha": "abc123"},
                }
            ]
        )
    }

    found = GitHub(ACCOUNT).find_pull_request("acme/widgets", "42-add-a-feature")

    assert found == github.PullRequest(
        7, "https://github.com/p/7", "abc123", draft=True
    )
    assert "head=acme:42-add-a-feature" in gh.calls[0]
    assert "state=open" in gh.calls[0]


def test_find_pull_request_returns_none_without_a_match(gh: FakeGh) -> None:
    gh.responses = {"repos/acme/widgets/pulls": "[]"}

    assert GitHub(ACCOUNT).find_pull_request("acme/widgets", "42-add-a-feature") is None


@pytest.mark.parametrize(
    ("response", "state"),
    [
        ({"state": "open", "merged_at": None}, "open"),
        ({"state": "closed", "merged_at": None}, "closed"),
        ({"state": "closed", "merged_at": "2026-10-14T10:00:00Z"}, "merged"),
    ],
)
def test_pull_request_state_reads_the_single_pull(
    gh: FakeGh, response: dict[str, Any], state: str
) -> None:
    gh.responses = {"repos/acme/widgets/pulls/7": json.dumps(response)}

    assert GitHub(ACCOUNT).pull_request_state("acme/widgets", 7) == state

    assert len(gh.calls) == 1
    call = gh.calls[0]
    assert call[call.index("--method") + 1] == "GET"
    assert "repos/acme/widgets/pulls/7" in call


def test_pull_request_files_reads_every_page_of_the_changed_files(gh: FakeGh) -> None:
    gh.responses = {
        "repos/acme/widgets/pulls/7/files?per_page=100": json.dumps(
            [{"filename": "src/app.py", "status": "added", "additions": 12}]
        )
        + json.dumps(
            [
                {
                    "filename": "docs/guide.md",
                    "status": "modified",
                    "additions": 1,
                    "deletions": 2,
                },
                {"filename": "old.py", "status": "removed", "deletions": 9},
            ]
        )
    }

    app, guide, old = GitHub(ACCOUNT).pull_request_files("acme/widgets", 7)

    call = gh.calls[0]
    assert "--paginate" in call
    assert "repos/acme/widgets/pulls/7/files?per_page=100" in call
    assert (app.path, app.status, app.additions, app.deletions) == (
        "src/app.py",
        "added",
        12,
        0,
    )
    assert (guide.path, guide.additions, guide.deletions) == ("docs/guide.md", 1, 2)
    assert (old.status, old.additions, old.deletions) == ("removed", 0, 9)


def test_create_pull_request_opens_a_draft(gh: FakeGh) -> None:
    gh.responses = {
        "repos/acme/widgets/pulls": json.dumps(
            {"number": 8, "html_url": "https://github.com/p/8", "draft": True}
        )
    }

    created = GitHub(ACCOUNT).create_pull_request(
        "acme/widgets",
        branch="42-add-a-feature",
        base="main",
        title="feat: add a feature (#42)",
        body="Closes #42",
    )

    assert created.number == 8
    assert json.loads(gh.inputs[0] or "") == {
        "title": "feat: add a feature (#42)",
        "head": "42-add-a-feature",
        "base": "main",
        "body": "Closes #42",
        "draft": True,
    }


def test_pull_request_comments_merge_the_three_kinds(gh: FakeGh) -> None:
    gh.responses = {
        "repos/acme/widgets/issues/7/comments?per_page=100": json.dumps(
            [api_comment(1, "Please rename it.")]
        ),
        "repos/acme/widgets/pulls/7/comments?per_page=100": json.dumps(
            [api_comment(1, "Typo here.", path="src/app.py", line=3)]
        ),
        "repos/acme/widgets/pulls/7/reviews?per_page=100": json.dumps(
            [
                api_comment(
                    5, "", updated_at=None, submitted_at="2026-10-14T11:00:00Z"
                ),
                api_comment(
                    6,
                    "Needs tests.",
                    updated_at=None,
                    submitted_at="2026-10-15",
                    state="CHANGES_REQUESTED",
                ),
            ]
        ),
    }

    comments = GitHub(ACCOUNT).pull_request_comments("acme/widgets", 7)

    assert [(comment.kind, comment.id) for comment in comments] == [
        ("conversation", 1),
        ("review_comment", 1),
        ("review", 6),
    ]
    assert (comments[1].path, comments[1].line) == ("src/app.py", 3)
    assert comments[2].updated_at == "2026-10-15"
    assert comments[2].state == "CHANGES_REQUESTED"


def test_pull_request_comments_reads_the_three_kinds_at_once(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Each request waits for the other two, so reading them one after another
    # breaks the barrier instead of returning.
    barrier = threading.Barrier(3, timeout=5)

    def run(arguments: list[str], **kwargs: object) -> str:
        barrier.wait()
        return json.dumps([api_comment(1, "Fine.")])

    monkeypatch.setattr(github, "run", run)

    comments = GitHub(ACCOUNT).pull_request_comments("acme/widgets", 7)

    assert [comment.kind for comment in comments] == [
        "conversation",
        "review_comment",
        "review",
    ]


def test_pull_request_comments_fail_when_one_kind_cannot_be_read(
    gh: FakeGh,
) -> None:
    gh.responses = {
        "repos/acme/widgets/issues/7/comments?per_page=100": "[]",
        "repos/acme/widgets/pulls/7/reviews?per_page=100": "[]",
    }

    with pytest.raises(AssertionError, match="Unexpected gh call"):
        GitHub(ACCOUNT).pull_request_comments("acme/widgets", 7)


@pytest.mark.parametrize(("body", "expected"), [("Text.", "Text."), (None, "")])
def test_pull_request_body_is_empty_without_a_description(
    gh: FakeGh, body: str | None, expected: str
) -> None:
    gh.responses = {"repos/acme/widgets/pulls/7": json.dumps({"body": body})}

    assert GitHub(ACCOUNT).pull_request_body("acme/widgets", 7) == expected


def test_edit_pull_request_body_patches_it(gh: FakeGh) -> None:
    gh.responses = {"repos/acme/widgets/pulls/7": "{}"}

    GitHub(ACCOUNT).edit_pull_request_body("acme/widgets", 7, "@new")

    call = gh.calls[0]
    assert call[call.index("--method") + 1] == "PATCH"
    assert json.loads(gh.inputs[0] or "") == {"body": "@new"}


def test_close_pull_request_patches_its_state(gh: FakeGh) -> None:
    gh.responses = {"repos/acme/widgets/pulls/7": "{}"}

    GitHub(ACCOUNT).close_pull_request("acme/widgets", 7)

    call = gh.calls[0]
    assert call[call.index("--method") + 1] == "PATCH"
    assert json.loads(gh.inputs[0] or "") == {"state": "closed"}


def test_reviews_read_each_summary_whatever_it_says(gh: FakeGh) -> None:
    gh.responses = {
        "repos/acme/widgets/pulls/7/reviews?per_page=100": json.dumps(
            [
                api_comment(5, "", state="CHANGES_REQUESTED"),
                api_comment(6, "Looks good.", state="APPROVED"),
            ]
        )
    }

    reviews = GitHub(ACCOUNT).reviews("acme/widgets", 7)

    assert [review.state for review in reviews] == ["CHANGES_REQUESTED", "APPROVED"]
    assert "--paginate" in gh.calls[0]


def test_merge_pull_request_squash_merges_it_titled_like_the_pull_request(
    gh: FakeGh,
) -> None:
    gh.responses = {"repos/acme/widgets/pulls/7/merge": json.dumps({"merged": True})}

    GitHub(ACCOUNT).merge_pull_request(
        "acme/widgets", 7, "feat: add a feature (#42)", "abc123"
    )

    call = gh.calls[0]
    assert call[call.index("--method") + 1] == "PUT"
    assert "repos/acme/widgets/pulls/7/merge" in call
    assert json.loads(gh.inputs[0] or "") == {
        "merge_method": "squash",
        "commit_title": "feat: add a feature (#42)",
        "sha": "abc123",
    }


def test_pull_requests_for_a_commit_are_read(gh: FakeGh) -> None:
    gh.responses = {
        "repos/acme/widgets/commits/abc123/pulls?per_page=100": json.dumps(
            [
                {
                    "number": 7,
                    "html_url": "https://github.com/acme/widgets/pull/7",
                    "head": {"ref": "wonka/42-x", "sha": "abc123"},
                }
            ]
        )
    }

    found = GitHub(ACCOUNT).pull_requests_for_commit("acme/widgets", "abc123")

    assert [(item.number, item.url) for item in found] == [
        (7, "https://github.com/acme/widgets/pull/7")
    ]
    assert "--paginate" in gh.calls[0]
