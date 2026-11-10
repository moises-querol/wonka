from __future__ import annotations

import base64
import json
import threading
from typing import Any

import pytest

from wonka.bot import IDENTITY
from wonka.git import (
    Comment,
    GitError,
    GitHub,
    GitHubHost,
    IssueReference,
    LabelledIssue,
    NotFoundError,
    RepositoryReference,
    ReviewThread,
    Trust,
    UserAccount,
    default_branch,
    github,
    process,
    remote_has_branch,
)

ACCOUNT = UserAccount(IDENTITY)


class FakeGh:
    """Answer `gh api` calls from canned responses keyed by request path."""

    def __init__(self, responses: dict[str, str]) -> None:
        self.responses = responses
        self.calls: list[list[str]] = []
        self.environments: list[dict[str, str]] = []
        self.inputs: list[str | None] = []

    def __call__(
        self,
        arguments: list[str],
        *,
        timeout: int,
        environment: dict[str, str],
        stdin: str | None = None,
    ) -> str:
        self.calls.append(arguments)
        self.environments.append(environment)
        self.inputs.append(stdin)
        for path, response in self.responses.items():
            if path in arguments:
                return response
        raise AssertionError(f"Unexpected gh call: {arguments}")


@pytest.fixture
def gh(monkeypatch: pytest.MonkeyPatch) -> FakeGh:
    fake = FakeGh({})
    monkeypatch.setattr(github, "run", fake)
    return fake


def _comment(identifier: int, body: str, **extra: object) -> dict[str, Any]:
    return {
        "id": identifier,
        "user": {"login": "maintainer"},
        "author_association": "OWNER",
        "body": body,
        "updated_at": "2026-10-14T10:00:00Z",
        **extra,
    }


def test_parse_issue_url() -> None:
    reference = IssueReference.parse(
        "https://github.com/acme/widgets/issues/42#issuecomment-1"
    )

    assert reference == IssueReference("acme", "widgets", 42)
    assert reference.slug == "acme/widgets"
    assert reference.url == "https://github.com/acme/widgets/issues/42"
    assert reference.clone_url == "https://github.com/acme/widgets.git"


@pytest.mark.parametrize(
    "url",
    [
        "design.md",
        "https://github.com/acme/widgets/pull/42",
        "https://gitlab.com/acme/widgets/issues/42",
        "https://github.com/../widgets/issues/42",
        "https://github.com/acme/../issues/42",
    ],
)
def test_parse_rejects_other_urls(url: str) -> None:
    with pytest.raises(ValueError, match="Not a GitHub issue URL"):
        IssueReference.parse(url)


@pytest.mark.parametrize(
    "web_url", ["https://octocorp.ghe.com", "https://ghe.example.com"]
)
def test_enterprise_issue_and_repository_urls(web_url: str) -> None:
    host = GitHubHost(web_url)
    issue = IssueReference.parse(f"{web_url}/acme/widgets/issues/42", host)
    repository = RepositoryReference.parse(f"{web_url}/acme/widgets.git/", host)

    assert issue.url == f"{web_url}/acme/widgets/issues/42"
    assert issue.clone_url == f"{web_url}/acme/widgets.git"
    assert repository.clone_url == f"{web_url}/acme/widgets.git"


def test_wrong_host_error_names_the_expected_host() -> None:
    host = GitHubHost("https://ghe.example.com")

    with pytest.raises(ValueError, match=r"ghe\.example\.com"):
        IssueReference.parse("https://github.com/acme/widgets/issues/42", host)
    with pytest.raises(ValueError, match=r"ghe\.example\.com"):
        RepositoryReference.parse("https://github.com/acme/widgets", host)


@pytest.mark.parametrize(
    "url",
    [
        "https://github.com/acme/widgets",
        "https://github.com/acme/widgets/",
        "https://github.com/acme/widgets.git",
        "https://github.com/acme/widgets.git/",
    ],
)
def test_parse_repository_url(url: str) -> None:
    reference = RepositoryReference.parse(url)

    assert reference == RepositoryReference("acme", "widgets")
    assert reference.slug == "acme/widgets"
    assert reference.clone_url == "https://github.com/acme/widgets.git"


@pytest.mark.parametrize(
    "url",
    [
        "https://gitlab.com/acme/widgets",
        "git@github.com:acme/widgets.git",
        "https://github.com/acme",
        "https://github.com/acme/widgets/issues",
        "https://github.com/../widgets",
        "https://github.com/acme/..",
        "https://github.com/acme/widgets/tree/main",
    ],
)
def test_parse_repository_rejects_other_urls(url: str) -> None:
    with pytest.raises(ValueError, match="Not a GitHub repository URL"):
        RepositoryReference.parse(url)


def test_current_user_reads_the_authenticated_login(gh: FakeGh) -> None:
    gh.responses = {"user": json.dumps({"login": "octocat"})}

    assert GitHub(ACCOUNT).current_user() == "octocat"
    assert gh.calls[0][-1] == "user"
    assert "--hostname" not in gh.calls[0]


def test_enterprise_api_calls_target_the_configured_host(gh: FakeGh) -> None:
    host = GitHubHost("https://ghe.example.com")
    gh.responses = {"user": json.dumps({"login": "octocat"})}

    assert GitHub(UserAccount(IDENTITY, host)).current_user() == "octocat"
    call = gh.calls[0]
    assert call[call.index("--hostname") + 1] == "ghe.example.com"
    assert gh.environments == [{"GH_HOST": "ghe.example.com"}]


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


def test_contents_decodes_base64_from_the_default_branch(gh: FakeGh) -> None:
    gh.responses = {
        "repos/acme/widgets/contents/uv.lock?ref=main": json.dumps(
            {"encoding": "base64", "content": base64.b64encode(b"lock data").decode()}
        )
    }

    assert GitHub(ACCOUNT).contents("acme/widgets", "uv.lock", "main") == b"lock data"


def test_contents_decodes_base64_that_github_breaks_into_lines(gh: FakeGh) -> None:
    data = b"version = 1\n" * 20
    encoded = base64.b64encode(data).decode()
    lines = "".join(f"{encoded[i : i + 60]}\n" for i in range(0, len(encoded), 60))
    gh.responses = {
        "repos/acme/widgets/contents/uv.lock?ref=main": json.dumps(
            {"encoding": "base64", "content": lines}
        )
    }

    assert GitHub(ACCOUNT).contents("acme/widgets", "uv.lock", "main") == data


@pytest.mark.parametrize(
    "payload",
    [
        {"encoding": "none", "content": "bG9jaw=="},
        {"encoding": "base64", "content": "not base64!"},
        {"encoding": "base64"},
    ],
)
def test_contents_rejects_missing_or_invalid_data(
    gh: FakeGh, payload: dict[str, str]
) -> None:
    gh.responses = {"repos/acme/widgets/contents/uv.lock?ref=main": json.dumps(payload)}

    with pytest.raises(GitError, match=r"contents for uv\.lock"):
        GitHub(ACCOUNT).contents("acme/widgets", "uv.lock", "main")


def test_ls_remote_uses_gh_credentials_and_forwards_the_account_environment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[tuple[list[str], dict[str, str] | None]] = []

    def run(
        arguments: list[str], *, timeout: int, environment: dict[str, str] | None = None
    ) -> str:
        calls.append((arguments, environment))
        return "ref: refs/heads/trunk\tHEAD\nabc123\tHEAD\n"

    monkeypatch.setattr(process, "run", run)

    branch = default_branch(
        "https://github.com/acme/widgets.git", environment={"GH_TOKEN": "account"}
    )

    assert branch == "trunk"
    arguments, environment = calls[0]
    assert "ls-remote" in arguments
    assert "--symref" in arguments
    assert not any("credential" in argument for argument in arguments)
    assert environment == {**process.CREDENTIALS, "GH_TOKEN": "account"}
    assert all("account" not in argument for argument in arguments)


def test_ls_remote_rejects_an_answer_without_a_default_branch(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(process, "run", lambda *args, **kwargs: "abc123\tHEAD\n")

    with pytest.raises(GitError, match="no default branch"):
        default_branch("https://github.com/acme/widgets.git")


@pytest.mark.parametrize(
    ("answer", "found"), [("abc\trefs/heads/dev\n", True), ("", False)]
)
def test_remote_has_branch_asks_for_that_one_head(
    monkeypatch: pytest.MonkeyPatch, answer: str, found: bool
) -> None:
    calls: list[list[str]] = []

    def run(arguments: list[str], **kwargs: object) -> str:
        calls.append(arguments)
        return answer

    monkeypatch.setattr(process, "run", run)

    assert remote_has_branch("https://github.com/acme/widgets.git", "dev") is found
    assert calls[0][-2:] == ["https://github.com/acme/widgets.git", "refs/heads/dev"]


def test_issue_reads_description_and_every_page_of_comments(gh: FakeGh) -> None:
    gh.responses = {
        "repos/acme/widgets/issues/42": json.dumps(
            {"title": "Add a feature", "body": None}
        ),
        # `gh api --paginate` prints one JSON array per page.
        "repos/acme/widgets/issues/42/comments?per_page=100": (
            json.dumps([_comment(1, "first")])
            + json.dumps([_comment(2, "second", author_association="NONE")])
        ),
    }

    issue = GitHub(ACCOUNT).issue(IssueReference("acme", "widgets", 42))

    assert issue.title == "Add a feature"
    assert issue.body == ""
    assert [comment.body for comment in issue.comments] == ["first", "second"]
    assert [Trust().trusts(comment) for comment in issue.comments] == [True, False]
    assert "--paginate" in gh.calls[1]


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
            [_comment(1, "orphan", user=None)]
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
        "repos/acme/widgets/issues/7/comments": json.dumps(_comment(9, "@file"))
    }

    assert GitHub(ACCOUNT).add_comment("acme/widgets", 7, "@file") == 9

    call = gh.calls[0]
    assert call[call.index("--method") + 1] == "POST"
    assert call[-2:] == ["--input", "-"]
    assert json.loads(gh.inputs[0] or "") == {"body": "@file"}


def test_a_long_body_goes_on_standard_input_not_in_an_argument(gh: FakeGh) -> None:
    gh.responses = {"repos/acme/widgets/issues/7/comments": json.dumps(_comment(9, ""))}
    body = "x" * 300_000

    GitHub(ACCOUNT).add_comment("acme/widgets", 7, body)

    assert max(len(argument) for argument in gh.calls[0]) < 1000
    assert json.loads(gh.inputs[0] or "") == {"body": body}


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


def test_edit_comment_patches_the_issue_comment(gh: FakeGh) -> None:
    gh.responses = {"repos/acme/widgets/issues/comments/9": "{}"}

    GitHub(ACCOUNT).edit_comment("acme/widgets", 9, "@status")

    call = gh.calls[0]
    assert call[call.index("--method") + 1] == "PATCH"
    assert json.loads(gh.inputs[0] or "") == {"body": "@status"}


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
                _comment(1, "person", user={"login": "maintainer", "type": "User"}),
                _comment(2, "bot", user={"login": "coderabbitai[bot]", "type": "Bot"}),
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
            [_comment(1, "Please rename it.")]
        ),
        "repos/acme/widgets/pulls/7/comments?per_page=100": json.dumps(
            [_comment(1, "Typo here.", path="src/app.py", line=3)]
        ),
        "repos/acme/widgets/pulls/7/reviews?per_page=100": json.dumps(
            [
                _comment(5, "", updated_at=None, submitted_at="2026-10-14T11:00:00Z"),
                _comment(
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
        return json.dumps([_comment(1, "Fine.")])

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


def test_checks_reads_every_page_of_a_commits_check_runs(gh: FakeGh) -> None:
    first = {
        "check_runs": [
            {
                "id": 1,
                "name": "lint",
                "status": "completed",
                "conclusion": "failure",
                "output": {"title": None, "summary": None},
                "app": {"slug": "github-actions"},
            }
        ]
    }
    second = {
        "check_runs": [
            {
                "id": 2,
                "name": "coverage",
                "status": "completed",
                "conclusion": "timed_out",
                "output": {"title": "Coverage", "summary": "Gave up."},
                "app": {"slug": "codecov"},
            },
            {"id": 3, "name": "tests", "status": "in_progress", "conclusion": None},
        ]
    }
    gh.responses = {
        "repos/acme/widgets/commits/abc123/check-runs?per_page=100": (
            json.dumps(first) + json.dumps(second)
        ),
        "repos/acme/widgets/commits/abc123/statuses?per_page=100": "[]",
    }

    lint, coverage, tests = GitHub(ACCOUNT).checks("acme/widgets", "abc123")

    assert all("--paginate" in call for call in gh.calls)
    assert (lint.failed, lint.pending, lint.actions, lint.summary) == (
        True,
        False,
        True,
        "",
    )
    assert (coverage.failed, coverage.actions) == (True, False)
    assert coverage.summary == "Coverage\nGave up."
    assert (tests.failed, tests.pending) == (False, True)


def test_checks_reads_the_latest_commit_status_of_each_context(gh: FakeGh) -> None:
    gh.responses = {
        "repos/acme/widgets/commits/abc123/check-runs?per_page=100": json.dumps(
            {"check_runs": []}
        ),
        "repos/acme/widgets/commits/abc123/statuses?per_page=100": json.dumps(
            [
                {
                    "id": 11,
                    "context": "ci/build",
                    "state": "success",
                    "description": "Built it",
                    "target_url": "https://ci.example.com/builds/11",
                },
                {
                    "id": 12,
                    "context": "ci/deploy",
                    "state": "failure",
                    "description": "Deploy failed",
                    "target_url": "https://ci.example.com/builds/12",
                },
                {
                    "id": 13,
                    "context": "ci/lint",
                    "state": "error",
                    "description": "Lint errored",
                    "target_url": "https://ci.example.com/builds/13",
                },
                {
                    "id": 14,
                    "context": "ci/e2e",
                    "state": "pending",
                    "description": "E2E is running",
                    "target_url": "https://ci.example.com/builds/14",
                },
                {
                    "id": 10,
                    "context": "ci/build",
                    "state": "failure",
                    "description": "An older build",
                },
                {"id": 15, "context": "", "state": "success"},
            ]
        ),
    }

    build, deploy, lint, e2e = GitHub(ACCOUNT).checks("acme/widgets", "abc123")

    assert all("--paginate" in call for call in gh.calls)
    assert len(gh.calls) == 2
    assert [check.name for check in (build, deploy, lint, e2e)] == [
        "ci/build",
        "ci/deploy",
        "ci/lint",
        "ci/e2e",
    ]
    assert (build.passed, build.summary, build.html_url) == (
        True,
        "Built it",
        "https://ci.example.com/builds/11",
    )
    assert (deploy.failed, deploy.conclusion) == (True, "failure")
    assert (lint.failed, lint.conclusion) == (True, "failure")
    assert (e2e.pending, e2e.conclusion) == (True, None)
    assert all(check.actions is False for check in (build, deploy, lint, e2e))


def test_check_log_keeps_what_leads_up_to_the_last_error(gh: FakeGh) -> None:
    lines = [
        "2026-10-14T10:00:00.1234567Z ##[group]Run make lint",
        *[f"2026-10-14T10:00:01.0000000Z noise {number}" for number in range(1000)],
        "2026-10-14T10:00:02.0000000Z feature.py:1:1: E501 line too long",
        "2026-10-14T10:00:02.5000000Z ##[error]Process completed with exit code 1.",
        "2026-10-14T10:00:03.0000000Z Post job cleanup.",
        "2026-10-14T10:00:03.5000000Z Cleaning up orphan processes",
    ]
    gh.responses = {"repos/acme/widgets/actions/jobs/1/logs": "\n".join(lines)}
    check = github.Check(1, "lint", "completed", "failure", actions=True)

    excerpt = GitHub(ACCOUNT).check_log("acme/widgets", check)

    assert excerpt.endswith(
        "feature.py:1:1: E501 line too long\n"
        "##[error]Process completed with exit code 1."
    )
    assert "2026-10-14" not in excerpt
    assert "Run make lint" not in excerpt
    assert len(excerpt) <= github.MAX_LOG_CHARS


def test_check_log_without_an_error_marker_is_its_end(gh: FakeGh) -> None:
    gh.responses = {"repos/acme/widgets/actions/jobs/1/logs": "first\nlast\n"}
    check = github.Check(1, "lint", "completed", "failure", actions=True)

    assert GitHub(ACCOUNT).check_log("acme/widgets", check) == "first\nlast"


def test_add_label_posts_its_name(gh: FakeGh) -> None:
    gh.responses = {"repos/acme/widgets/issues/42/labels": "[]"}

    GitHub(ACCOUNT).add_label("acme/widgets", 42, "wk-stuck")

    call = gh.calls[0]
    assert call[call.index("--method") + 1] == "POST"
    assert call[call.index("--raw-field") + 1] == "labels[]=wk-stuck"


def test_a_404_is_told_apart_from_other_failures(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def missing(arguments: list[str], **kwargs: object) -> str:
        raise GitError("gh failed: gh: Not Found (HTTP 404)")

    monkeypatch.setattr(github, "run", missing)

    with pytest.raises(NotFoundError):
        GitHub(ACCOUNT).edit_comment("acme/widgets", 9, "status")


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
                _comment(5, "", state="CHANGES_REQUESTED"),
                _comment(6, "Looks good.", state="APPROVED"),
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


class FlakyGh:
    """Fail a `gh` call with each of `failures` in turn, then answer."""

    def __init__(self, *failures: str) -> None:
        self.failures = list(failures)
        self.calls = 0

    def __call__(self, arguments: list[str], **kwargs: object) -> str:
        self.calls += 1
        if self.failures:
            raise GitError(self.failures.pop(0))
        return "{}"


@pytest.fixture
def waits(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    waited: list[float] = []
    monkeypatch.setattr(process, "sleep", waited.append)
    return waited


BAD_GATEWAY = "gh failed: gh: Bad Gateway (HTTP 502)"
NOT_SENT = "gh failed: dial tcp: lookup api.github.com: no such host"
RATE_LIMITED = "gh failed: gh: API rate limit exceeded for user (HTTP 403)"


@pytest.mark.parametrize(
    "failure",
    [
        BAD_GATEWAY,
        NOT_SENT,
        RATE_LIMITED,
        "gh did not finish within 60 seconds.",
        "gh failed: read tcp: connection reset by peer",
        "gh failed: SSL error while reading the answer",
    ],
)
def test_a_read_is_retried_after_a_passing_failure(
    monkeypatch: pytest.MonkeyPatch, waits: list[float], failure: str
) -> None:
    fake = FlakyGh(failure)
    monkeypatch.setattr(github, "run", fake)

    GitHub(ACCOUNT)._api("a/b", "repos/a/b")

    assert fake.calls == 2
    assert len(waits) == 1


def test_a_rate_limit_waits_far_longer_than_a_network_failure(
    monkeypatch: pytest.MonkeyPatch, waits: list[float]
) -> None:
    monkeypatch.setattr(github, "run", FlakyGh(RATE_LIMITED, BAD_GATEWAY))

    GitHub(ACCOUNT)._api("a/b", "repos/a/b")

    assert waits[0] >= 30
    assert waits[1] <= 4


@pytest.mark.parametrize("method", ["POST", "PUT"])
def test_a_write_that_may_have_happened_is_not_repeated(
    monkeypatch: pytest.MonkeyPatch, waits: list[float], method: str
) -> None:
    fake = FlakyGh(BAD_GATEWAY)
    monkeypatch.setattr(github, "run", fake)

    with pytest.raises(GitError, match="HTTP 502"):
        GitHub(ACCOUNT)._api("a/b", "--method", method, "repos/a/b", fields={"x": 1})

    assert fake.calls == 1
    assert waits == []


def test_a_comment_is_not_posted_twice_after_a_lost_answer(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake = FlakyGh("gh did not finish within 60 seconds.")
    monkeypatch.setattr(github, "run", fake)

    with pytest.raises(GitError):
        GitHub(ACCOUNT).reply_in_thread("a/b", 1, 2, "Done.")

    assert fake.calls == 1


@pytest.mark.parametrize("failure", [NOT_SENT, RATE_LIMITED])
def test_a_write_github_did_not_carry_out_is_retried(
    monkeypatch: pytest.MonkeyPatch, failure: str
) -> None:
    fake = FlakyGh(failure)
    monkeypatch.setattr(github, "run", fake)

    GitHub(ACCOUNT)._api("a/b", "--method", "POST", "repos/a/b", fields={"x": 1})

    assert fake.calls == 2


@pytest.mark.parametrize(
    "arguments",
    [
        ("--method", "PATCH", "repos/a/b"),
        ("--method", "DELETE", "repos/a/b"),
        ("graphql", "--raw-field", "query=mutation { x }"),
    ],
)
def test_a_write_that_repeats_harmlessly_is_retried(
    monkeypatch: pytest.MonkeyPatch, arguments: tuple[str, ...]
) -> None:
    fake = FlakyGh(BAD_GATEWAY)
    monkeypatch.setattr(github, "run", fake)

    GitHub(ACCOUNT)._api("a/b", *arguments)

    assert fake.calls == 2


@pytest.mark.parametrize(
    ("failure", "raised"),
    [
        ("gh failed: gh: Not Found (HTTP 404)", NotFoundError),
        ("gh failed: gh: Bad credentials (HTTP 401)", GitError),
        ("gh failed: gh: Validation Failed (HTTP 422)", GitError),
    ],
)
def test_a_lasting_failure_is_raised_at_once(
    monkeypatch: pytest.MonkeyPatch,
    waits: list[float],
    failure: str,
    raised: type[Exception],
) -> None:
    fake = FlakyGh(failure)
    monkeypatch.setattr(github, "run", fake)

    with pytest.raises(raised):
        GitHub(ACCOUNT)._api("a/b", "repos/a/b")

    assert fake.calls == 1
    assert waits == []


def test_the_last_failure_is_raised_once_the_retries_are_spent(
    monkeypatch: pytest.MonkeyPatch, waits: list[float]
) -> None:
    fake = FlakyGh(*[BAD_GATEWAY] * 9)
    monkeypatch.setattr(github, "run", fake)

    with pytest.raises(GitError, match="HTTP 502"):
        GitHub(ACCOUNT)._api("a/b", "repos/a/b")

    assert fake.calls == 4
    assert len(waits) == 3


def test_latest_commit_reads_the_head_of_a_branch(gh: FakeGh) -> None:
    gh.responses = {
        "repos/acme/widgets/branches/main": json.dumps({"commit": {"sha": "abc123"}})
    }

    assert GitHub(ACCOUNT).latest_commit("acme/widgets", "main") == "abc123"
    assert gh.calls[0][-1] == "repos/acme/widgets/branches/main"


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


def test_a_check_keeps_the_link_to_its_run(gh: FakeGh) -> None:
    gh.responses = {
        "repos/acme/widgets/commits/abc123/check-runs?per_page=100": json.dumps(
            {
                "check_runs": [
                    {
                        "id": 1,
                        "name": "lint",
                        "status": "completed",
                        "conclusion": "failure",
                        "html_url": "https://github.com/acme/widgets/runs/1",
                    }
                ]
            }
        ),
        "repos/acme/widgets/commits/abc123/statuses?per_page=100": "[]",
    }

    (lint,) = GitHub(ACCOUNT).checks("acme/widgets", "abc123")

    assert lint.html_url == "https://github.com/acme/widgets/runs/1"
