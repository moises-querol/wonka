from __future__ import annotations

import json

import pytest
from fake_github import FakeGh, api_comment

from wonka.bot import IDENTITY
from wonka.git import (
    Comment,
    GitHub,
    GitHubHost,
    IssueReference,
    LabelledIssue,
    Trust,
    UserAccount,
)

ACCOUNT = UserAccount(IDENTITY)


def test_issue_reads_description_and_every_page_of_comments(gh: FakeGh) -> None:
    gh.responses = {
        "repos/acme/widgets/issues/42": json.dumps(
            {"title": "Add a feature", "body": None}
        ),
        # `gh api --paginate` prints one JSON array per page.
        "repos/acme/widgets/issues/42/comments?per_page=100": (
            json.dumps([api_comment(1, "first")])
            + json.dumps([api_comment(2, "second", author_association="NONE")])
        ),
    }

    issue = GitHub(ACCOUNT).issue(IssueReference("acme", "widgets", 42))

    assert issue.title == "Add a feature"
    assert issue.body == ""
    assert [comment.body for comment in issue.comments] == ["first", "second"]
    assert [Trust().trusts(comment) for comment in issue.comments] == [True, False]
    assert "--paginate" in gh.calls[1]


def test_issue_details_reads_who_opened_the_issue_and_their_role(gh: FakeGh) -> None:
    gh.responses = {
        "repos/acme/widgets/issues/42": json.dumps(
            {
                "title": "T",
                "body": "B",
                "user": {"login": "Mona"},
                "author_association": "MEMBER",
            }
        )
    }

    issue = GitHub(ACCOUNT).issue_details(IssueReference("acme", "widgets", 42))

    assert (issue.author, issue.association) == ("Mona", "MEMBER")


@pytest.mark.parametrize(("state", "is_open"), [("open", True), ("closed", False)])
def test_issue_details_reads_whether_the_issue_is_open(
    gh: FakeGh, state: str, is_open: bool
) -> None:
    gh.responses = {
        "repos/acme/widgets/issues/42": json.dumps(
            {"title": "T", "body": "B", "state": state}
        )
    }

    issue = GitHub(ACCOUNT).issue_details(IssueReference("acme", "widgets", 42))

    assert issue.open is is_open


def test_comment_from_a_deleted_account_has_a_placeholder_author(gh: FakeGh) -> None:
    gh.responses = {
        "repos/acme/widgets/issues/42": json.dumps({"title": "T", "body": "B"}),
        "repos/acme/widgets/issues/42/comments?per_page=100": json.dumps(
            [api_comment(1, "orphan", user=None)]
        ),
    }

    issue = GitHub(ACCOUNT).issue(IssueReference("acme", "widgets", 42))

    assert issue.comments[0].author == "ghost"


def test_labelled_issues_leaves_out_pull_requests_and_sorts_by_number(
    gh: FakeGh,
) -> None:
    gh.responses = {
        "repos/acme/widgets/issues": json.dumps(
            [
                {
                    "html_url": "https://github.com/acme/widgets/issues/9",
                    "issue_dependencies_summary": {"total_blocked_by": 2},
                },
                {
                    "html_url": "https://github.com/acme/widgets/pull/8",
                    "pull_request": {},
                },
            ]
        )
        + json.dumps([{"html_url": "https://github.com/acme/widgets/issues/3"}])
    }

    issues = GitHub(ACCOUNT).labelled_issues("acme/widgets", "wonka")

    assert issues == (
        LabelledIssue(IssueReference("acme", "widgets", 3)),
        LabelledIssue(IssueReference("acme", "widgets", 9), 2),
    )
    call = gh.calls[0]
    assert "--paginate" in call
    assert "state=open" in call
    assert "labels=wonka" in call
    assert len(gh.calls) == 1


def test_organisation_search_reads_pages_and_excludes_pull_requests(
    gh: FakeGh,
) -> None:
    host = GitHubHost("https://ghe.example.com")
    gh.responses = {
        "search/issues": (
            json.dumps(
                {
                    "items": [
                        {
                            "html_url": "https://ghe.example.com/acme/widgets/issues/9",
                            "created_at": "2026-10-14T10:00:00Z",
                            "issue_dependencies_summary": {"total_blocked_by": 2},
                        },
                        {
                            "html_url": "https://ghe.example.com/acme/widgets/pull/8",
                            "pull_request": {},
                        },
                    ]
                }
            )
            + json.dumps(
                {
                    "items": [
                        {"html_url": "https://ghe.example.com/other/gadgets/issues/3"}
                    ]
                }
            )
        )
    }

    issues = GitHub(UserAccount(IDENTITY, host)).organisation_issues("acme", "wonka")

    assert issues == (
        LabelledIssue(
            IssueReference("acme", "widgets", 9, host),
            2,
            "2026-10-14T10:00:00Z",
        ),
        LabelledIssue(IssueReference("other", "gadgets", 3, host)),
    )
    call = gh.calls[0]
    assert call[call.index("--hostname") + 1] == "ghe.example.com"
    assert 'q=org:acme label:"wonka" is:issue is:open' in call
    assert "--paginate" in call
    assert len(gh.calls) == 1


def test_open_blocking_issues_returns_only_open_blockers(gh: FakeGh) -> None:
    path = "repos/acme/widgets/issues/42/dependencies/blocked_by"
    gh.responses = {
        path: json.dumps(
            [
                {
                    "html_url": "https://github.com/acme/widgets/issues/41",
                    "state": "open",
                },
                {
                    "html_url": "https://github.com/other/gadgets/issues/8",
                    "state": "open",
                },
                {
                    "html_url": "https://github.com/acme/widgets/issues/40",
                    "state": "closed",
                },
            ]
        )
    }
    reference = IssueReference("acme", "widgets", 42)

    blockers = GitHub(ACCOUNT).open_blocking_issues(reference)

    assert blockers == (
        IssueReference("acme", "widgets", 41),
        IssueReference("other", "gadgets", 8),
    )
    call = gh.calls[0]
    assert "--paginate" in call
    assert call[call.index("--method") + 1] == "GET"
    assert path in call
    assert "per_page=100" in call


def test_add_comment_posts_the_body_as_plain_text(gh: FakeGh) -> None:
    gh.responses = {
        "repos/acme/widgets/issues/7/comments": json.dumps(api_comment(9, "@file"))
    }

    assert GitHub(ACCOUNT).add_comment("acme/widgets", 7, "@file") == 9

    call = gh.calls[0]
    assert call[call.index("--method") + 1] == "POST"
    assert call[-2:] == ["--input", "-"]
    assert json.loads(gh.inputs[0] or "") == {"body": "@file"}


def test_a_long_body_goes_on_standard_input_not_in_an_argument(gh: FakeGh) -> None:
    gh.responses = {
        "repos/acme/widgets/issues/7/comments": json.dumps(api_comment(9, ""))
    }
    body = "x" * 300_000

    GitHub(ACCOUNT).add_comment("acme/widgets", 7, body)

    assert max(len(argument) for argument in gh.calls[0]) < 1000
    assert json.loads(gh.inputs[0] or "") == {"body": body}


def test_comment_updated_at_reads_githubs_time(gh: FakeGh) -> None:
    gh.responses = {
        "repos/acme/widgets/issues/comments/9": json.dumps(
            {"updated_at": "2026-01-01T00:00:00Z"}
        )
    }

    assert (
        GitHub(ACCOUNT).comment_updated_at("acme/widgets", 9) == "2026-01-01T00:00:00Z"
    )


def test_edit_comment_patches_the_issue_comment(gh: FakeGh) -> None:
    gh.responses = {"repos/acme/widgets/issues/comments/9": "{}"}

    GitHub(ACCOUNT).edit_comment("acme/widgets", 9, "@status")

    call = gh.calls[0]
    assert call[call.index("--method") + 1] == "PATCH"
    assert json.loads(gh.inputs[0] or "") == {"body": "@status"}


@pytest.mark.parametrize(
    ("kind", "path"),
    [
        ("conversation", "repos/acme/widgets/issues/comments/9/reactions"),
        ("review_comment", "repos/acme/widgets/pulls/comments/9/reactions"),
    ],
)
def test_add_reaction_posts_a_thumbs_up_where_the_kind_of_comment_takes_it(
    gh: FakeGh, kind: str, path: str
) -> None:
    gh.responses = {path: "{}"}
    comment = Comment(9, kind, "maintainer", "OWNER", "@wonka", "")

    GitHub(ACCOUNT).add_reaction("acme/widgets", comment)

    (call,) = gh.calls
    assert call[call.index("--method") + 1] == "POST"
    assert path in call
    assert json.loads(gh.inputs[0] or "") == {"content": "+1"}


def test_add_reaction_skips_a_review_summary(gh: FakeGh) -> None:
    comment = Comment(9, "review", "maintainer", "OWNER", "@wonka", "")

    GitHub(ACCOUNT).add_reaction("acme/widgets", comment)

    assert gh.calls == []


def test_remove_label_deletes_it_by_its_encoded_name(gh: FakeGh) -> None:
    gh.responses = {"repos/acme/widgets/issues/42/labels/needs%20wonka": "[]"}

    GitHub(ACCOUNT).remove_label("acme/widgets", 42, "needs wonka")

    call = gh.calls[0]
    assert call[call.index("--method") + 1] == "DELETE"


def test_a_comment_is_a_bots_when_github_types_its_author_as_bot(
    gh: FakeGh,
) -> None:
    gh.responses = {
        "repos/acme/widgets/issues/42/comments?per_page=100": json.dumps(
            [
                api_comment(1, "person", user={"login": "maintainer", "type": "User"}),
                api_comment(
                    2, "bot", user={"login": "coderabbitai[bot]", "type": "Bot"}
                ),
            ]
        )
    }

    comments = GitHub(ACCOUNT).issue_comments(IssueReference("acme", "widgets", 42))

    assert [(comment.author, comment.bot) for comment in comments] == [
        ("maintainer", False),
        ("coderabbitai[bot]", True),
    ]


@pytest.mark.parametrize(
    ("association", "author", "trusted"),
    [
        ("OWNER", "owner", True),
        ("COLLABORATOR", "contractor", False),
        ("NONE", "CodeRabbitAI[bot]", True),
        ("NONE", "stranger", False),
    ],
)
def test_trust_takes_listed_roles_and_logins_in_any_case(
    association: str, author: str, trusted: bool
) -> None:
    trust = Trust(frozenset({"OWNER", "MEMBER"}), frozenset({"coderabbitai[bot]"}))
    comment = Comment(1, "conversation", author, association, "Hi.", "t1")

    assert trust.trusts(comment) is trusted


def test_add_label_posts_its_name(gh: FakeGh) -> None:
    gh.responses = {"repos/acme/widgets/issues/42/labels": "[]"}

    GitHub(ACCOUNT).add_label("acme/widgets", 42, "wk-stuck")

    call = gh.calls[0]
    assert call[call.index("--method") + 1] == "POST"
    assert call[call.index("--raw-field") + 1] == "labels[]=wk-stuck"


def test_create_issue_posts_its_title_and_body(gh: FakeGh) -> None:
    gh.responses = {"repos/acme/widgets/issues": json.dumps({"number": 43})}

    reference = GitHub(ACCOUNT).create_issue(
        "acme/widgets", "The base branch is broken", "Commit abc123 failed."
    )

    assert reference == IssueReference("acme", "widgets", 43)
    call = gh.calls[0]
    assert call[call.index("--method") + 1] == "POST"
    assert json.loads(gh.inputs[0] or "") == {
        "title": "The base branch is broken",
        "body": "Commit abc123 failed.",
    }


def test_close_issue_patches_its_state(gh: FakeGh) -> None:
    gh.responses = {"repos/acme/widgets/issues/43": "{}"}

    GitHub(ACCOUNT).close_issue("acme/widgets", 43)

    call = gh.calls[0]
    assert call[call.index("--method") + 1] == "PATCH"
    assert json.loads(gh.inputs[0] or "") == {"state": "closed"}


def test_labelled_issues_can_include_every_state(gh: FakeGh) -> None:
    gh.responses = {
        "repos/acme/widgets/issues": json.dumps(
            [{"html_url": "https://github.com/acme/widgets/issues/3"}]
        )
    }

    issues = GitHub(ACCOUNT).labelled_issues("acme/widgets", "wonka", state="all")

    assert issues == (LabelledIssue(IssueReference("acme", "widgets", 3)),)
    assert "state=all" in gh.calls[0]


def test_labelled_issues_read_the_body_state_and_comment_count(gh: FakeGh) -> None:
    gh.responses = {
        "repos/acme/widgets/issues": json.dumps(
            [
                {
                    "html_url": "https://github.com/acme/widgets/issues/3",
                    "body": "Fails at commit a",
                    "state": "closed",
                    "comments": 2,
                },
                {"html_url": "https://github.com/acme/widgets/issues/4", "body": None},
            ]
        )
    }

    closed, unknown = GitHub(ACCOUNT).labelled_issues(
        "acme/widgets", "wonka", state="all"
    )

    assert (closed.body, closed.open, closed.comments) == (
        "Fails at commit a",
        False,
        2,
    )
    assert (unknown.body, unknown.open, unknown.comments) == ("", True, 0)


def test_sub_issues_lists_every_page_with_its_state(gh: FakeGh) -> None:
    path = "repos/acme/tracker/issues/42/sub_issues"
    gh.responses = {
        path: json.dumps(
            [{"html_url": "https://github.com/acme/tracker/issues/43", "state": "open"}]
        )
        + json.dumps(
            [
                {
                    "html_url": "https://github.com/acme/tracker/issues/44",
                    "state": "closed",
                }
            ]
        )
    }

    found = GitHub(ACCOUNT).sub_issues(IssueReference("acme", "tracker", 42))

    assert [(issue.reference.number, issue.open) for issue in found] == [
        (43, True),
        (44, False),
    ]
    call = gh.calls[0]
    assert "--paginate" in call
    assert call[call.index("--method") + 1] == "GET"


def test_blocked_by_lists_closed_blockers_too(gh: FakeGh) -> None:
    gh.responses = {
        "repos/acme/tracker/issues/44/dependencies/blocked_by": json.dumps(
            [
                {
                    "html_url": "https://github.com/acme/tracker/issues/43",
                    "state": "closed",
                }
            ]
        )
    }

    found = GitHub(ACCOUNT).blocked_by(IssueReference("acme", "tracker", 44))

    assert [(issue.reference.number, issue.open) for issue in found] == [(43, False)]


def test_issue_id_reads_the_numeric_id(gh: FakeGh) -> None:
    gh.responses = {"repos/acme/tracker/issues/43": json.dumps({"id": 9043})}

    assert GitHub(ACCOUNT).issue_id(IssueReference("acme", "tracker", 43)) == 9043


def test_add_sub_issue_posts_the_sub_issue_id_once(gh: FakeGh) -> None:
    gh.responses = {"repos/acme/tracker/issues/42/sub_issues": "{}"}

    GitHub(ACCOUNT).add_sub_issue(IssueReference("acme", "tracker", 42), 9043)

    call = gh.calls[0]
    assert call[call.index("--method") + 1] == "POST"
    assert json.loads(gh.inputs[0] or "") == {"sub_issue_id": 9043}
    assert len(gh.calls) == 1


def test_add_blocked_by_posts_the_blocker_id(gh: FakeGh) -> None:
    path = "repos/acme/tracker/issues/44/dependencies/blocked_by"
    gh.responses = {path: "{}"}

    GitHub(ACCOUNT).add_blocked_by(IssueReference("acme", "tracker", 44), 9043)

    call = gh.calls[0]
    assert call[call.index("--method") + 1] == "POST"
    assert path in call
    assert json.loads(gh.inputs[0] or "") == {"issue_id": 9043}


@pytest.mark.parametrize(
    ("payload", "expected"),
    [
        (
            {"has_issues": True, "permissions": {"pull": True, "triage": True}},
            (True, frozenset({"pull", "triage"})),
        ),
        ({"has_issues": False}, (False, frozenset())),
    ],
)
def test_repository_access_reads_issues_and_roles(
    gh: FakeGh, payload: dict[str, object], expected: tuple[bool, frozenset[str]]
) -> None:
    gh.responses = {"repos/acme/tracker": json.dumps(payload)}

    assert GitHub(ACCOUNT).repository_access("acme/tracker") == expected
