"""GitHub issues, comments, and pull requests through the GitHub CLI."""

from __future__ import annotations

import base64
import binascii
import json
import re
import urllib.parse
from collections.abc import Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, replace
from typing import Any, Literal, cast

from wonka.git.account import Account
from wonka.git.host import GITHUB_COM, GitHubHost
from wonka.git.process import GitError, retried, run

# The repository roles that may be trusted; anyone has a wider role, such as
# CONTRIBUTOR, on a public repository.
ASSOCIATIONS = ("OWNER", "MEMBER", "COLLABORATOR")
_FAILED_CONCLUSIONS = {"failure", "timed_out"}
# Conclusions that leave nothing to fix.
_PASSED_CONCLUSIONS = {"success", "neutral", "skipped"}
# States a commit status can finish in; `pending` and `queued` cannot.
FINAL_STATUS_STATES = frozenset({"success", "failure", "error"})
_STATUS_CONCLUSIONS = {
    "success": "success",
    "failure": "failure",
    "error": "failure",
}
_ACTIONS_APP = "github-actions"
_REPEATABLE_METHODS = {"GET", "PATCH", "DELETE"}
_LOG_TIMESTAMP = re.compile(r"^\d{4}-\d\d-\d\dT[\d:.]+Z ", re.MULTILINE)
_LOG_ERROR = "##[error]"
MAX_LOG_CHARS = 4000
# A JSON object from GitHub's API, read field by field where it is parsed.
JsonObject = dict[str, Any]
PullRequestState = Literal["merged", "closed", "open"]
_SLUG = re.compile(r"(?P<owner>[\w.-]+)/(?P<repository>[\w.-]+)")
# Names that would lead a path out of its folder, which no repository has.
_DOTS = {".", ".."}


class NotFoundError(GitError):
    """GitHub answered 404: what the request names does not exist, or is hidden."""


def is_slug(text: str) -> bool:
    """Whether text names a repository as `<owner>/<repository>`."""
    match = _SLUG.fullmatch(text)
    return match is not None and not {match["owner"], match["repository"]} & _DOTS


@dataclass(frozen=True)
class RepositoryReference:
    """A repository on the configured host, accepted with or without .git."""

    owner: str
    repository: str
    host: GitHubHost = GITHUB_COM

    @classmethod
    def parse(cls, url: str, host: GitHubHost = GITHUB_COM) -> RepositoryReference:
        match = re.fullmatch(
            re.escape(host.web_url)
            + r"/(?P<owner>[\w.-]+)/(?P<repository>[\w.-]+?)(?:\.git)?/?",
            url.strip(),
        )
        if not match or {match["owner"], match["repository"]} & _DOTS:
            raise ValueError(
                f"Not a GitHub repository URL on {host.hostname}: {url}. Expected "
                f"{host.web_url}/<owner>/<repository> or an issue URL."
            )
        return cls(match["owner"], match["repository"], host)

    @classmethod
    def from_slug(cls, slug: str, host: GitHubHost = GITHUB_COM) -> RepositoryReference:
        """Name a repository given as `<owner>/<repository>`."""
        if not is_slug(slug):
            raise ValueError(
                f"Not a repository: {slug}. Expected <owner>/<repository>."
            )
        owner, repository = slug.split("/")
        return cls(owner, repository, host)

    @property
    def slug(self) -> str:
        return f"{self.owner}/{self.repository}"

    @property
    def clone_url(self) -> str:
        return f"{self.host.web_url}/{self.slug}.git"


@dataclass(frozen=True)
class IssueReference:
    """The repository and number a GitHub issue URL points to."""

    owner: str
    repository: str
    number: int
    host: GitHubHost = GITHUB_COM

    @classmethod
    def from_slug(cls, slug: str, number: int, host: GitHubHost) -> IssueReference:
        """Name issue `number` of a repository given as `<owner>/<repository>`."""
        owner, repository = slug.split("/")
        return cls(owner, repository, number, host)

    @classmethod
    def parse(cls, url: str, host: GitHubHost = GITHUB_COM) -> IssueReference:
        match = re.fullmatch(
            re.escape(host.web_url)
            + r"/(?P<owner>[\w.-]+)/(?P<repository>[\w.-]+)"
            + r"/issues/(?P<number>\d+)(?:[/?#].*)?",
            url.strip(),
        )
        if not match or {match["owner"], match["repository"]} & _DOTS:
            raise ValueError(
                f"Not a GitHub issue URL on {host.hostname}: {url}. Expected "
                f"{host.web_url}/<owner>/<repository>/issues/<number>."
            )
        return cls(match["owner"], match["repository"], int(match["number"]), host)

    @property
    def slug(self) -> str:
        return f"{self.owner}/{self.repository}"

    @property
    def url(self) -> str:
        return f"{self.host.web_url}/{self.slug}/issues/{self.number}"

    @property
    def clone_url(self) -> str:
        return f"{self.host.web_url}/{self.slug}.git"


@dataclass(frozen=True)
class LabelledIssue:
    """An issue from a labelled listing and its total blocker count."""

    reference: IssueReference
    total_blocked_by: int = 0
    created_at: str = ""
    title: str = ""


@dataclass(frozen=True)
class Comment:
    """A comment on an issue or pull request.

    `kind` is `conversation`, `review_comment` (attached to a file), or
    `review`. Identifiers are unique only within one kind. `in_reply_to` is
    the first comment of the thread a reply on a file belongs to. `state` is
    the review summary's `CHANGES_REQUESTED`, `APPROVED`, `COMMENTED`, or
    `DISMISSED`, and empty for the other kinds.
    """

    id: int
    kind: str
    author: str
    association: str
    body: str
    updated_at: str
    path: str | None = None
    line: int | None = None
    bot: bool = False
    in_reply_to: int | None = None
    state: str = ""


@dataclass(frozen=True)
class Trust:
    """Whose comments are read: repository roles, and logins whatever their role.

    `logins` are in lower case, since GitHub logins ignore case.
    """

    associations: frozenset[str] = frozenset(ASSOCIATIONS)
    logins: frozenset[str] = frozenset()

    def trusts(self, comment: Comment) -> bool:
        return (
            comment.association in self.associations
            or comment.author.lower() in self.logins
        )


@dataclass(frozen=True)
class ReviewThread:
    """A thread of comments on a file of a pull request.

    `bot` says whether a bot started it, and `comments` holds the ids of the
    comments in it.
    """

    id: str
    resolved: bool
    bot: bool
    comments: frozenset[int]


@dataclass(frozen=True)
class Issue:
    reference: IssueReference
    title: str
    body: str
    comments: tuple[Comment, ...]
    labels: tuple[str, ...] = ()
    open: bool = True


@dataclass(frozen=True)
class PullRequest:
    """An open pull request; `head_commit` is the commit its checks ran on.

    `node_id` is its GraphQL id, which changing its draft state needs, and
    `branch` the name of its head branch.
    """

    number: int
    url: str
    head_commit: str = ""
    draft: bool = False
    node_id: str = ""
    title: str = ""
    branch: str = ""


@dataclass(frozen=True)
class Check:
    """The latest run of one check on a commit, such as a CI job.

    `status` is `queued`, `in_progress`, or `completed`; `conclusion` is set
    once it completed. `actions` says whether GitHub Actions ran it, which is
    what makes its log readable.
    """

    id: int
    name: str
    status: str
    conclusion: str | None
    summary: str = ""
    actions: bool = False
    log: str = ""
    html_url: str = ""

    @property
    def failed(self) -> bool:
        return self.conclusion in _FAILED_CONCLUSIONS

    @property
    def pending(self) -> bool:
        return self.status != "completed"

    @property
    def passed(self) -> bool:
        return not self.pending and self.conclusion in _PASSED_CONCLUSIONS


@dataclass(frozen=True)
class PullRequestFile:
    """One file a pull request changed, with its line counts from GitHub.

    `status` is `added`, `modified`, `removed`, `renamed`, `copied`,
    `changed`, or `unchanged`.
    """

    path: str
    status: str
    additions: int
    deletions: int


def _comment(payload: JsonObject, kind: str) -> Comment:
    user = payload.get("user") or {}
    return Comment(
        id=int(payload["id"]),
        kind=kind,
        author=str(user.get("login", "ghost")),
        association=str(payload.get("author_association", "NONE")),
        body=str(payload.get("body") or ""),
        updated_at=str(payload.get("updated_at") or payload.get("submitted_at") or ""),
        path=payload.get("path"),
        line=payload.get("line"),
        bot=user.get("type") == "Bot",
        in_reply_to=payload.get("in_reply_to_id"),
        state=str(payload.get("state") or ""),
    )


def _labelled_issue(payload: JsonObject, host: GitHubHost) -> LabelledIssue:
    summary = payload.get("issue_dependencies_summary") or {}
    return LabelledIssue(
        IssueReference.parse(str(payload["html_url"]), host),
        int(summary.get("total_blocked_by", 0)),
        str(payload.get("created_at") or ""),
        str(payload.get("title") or ""),
    )


def _pull_request(payload: JsonObject) -> PullRequest:
    return PullRequest(
        number=int(payload["number"]),
        url=str(payload["html_url"]),
        head_commit=str((payload.get("head") or {}).get("sha") or ""),
        draft=bool(payload.get("draft")),
        node_id=str(payload.get("node_id") or ""),
        title=str(payload.get("title") or ""),
        branch=str((payload.get("head") or {}).get("ref") or ""),
    )


def _check(payload: JsonObject) -> Check:
    output = payload.get("output") or {}
    summary = [output.get("title"), output.get("summary")]
    return Check(
        id=int(payload["id"]),
        name=str(payload["name"]),
        status=str(payload.get("status") or ""),
        conclusion=payload.get("conclusion"),
        summary="\n".join(str(piece) for piece in summary if piece),
        actions=(payload.get("app") or {}).get("slug") == _ACTIONS_APP,
        html_url=str(payload.get("html_url") or ""),
    )


def _commit_status(payload: JsonObject) -> Check:
    state = str(payload.get("state") or "")
    return Check(
        id=int(payload["id"]),
        name=str(payload.get("context") or ""),
        status="completed" if state in FINAL_STATUS_STATES else "in_progress",
        conclusion=_STATUS_CONCLUSIONS.get(state),
        summary=str(payload.get("description") or ""),
        html_url=str(payload.get("target_url") or ""),
    )


def _commit_statuses(payloads: list[JsonObject]) -> tuple[Check, ...]:
    """Keep the latest commit status of each context, GitHub's newest first."""
    latest: dict[str, Check] = {}
    for payload in payloads:
        check = _commit_status(payload)
        if check.name and check.name not in latest:
            latest[check.name] = check
    return tuple(latest.values())


def _pull_request_file(payload: JsonObject) -> PullRequestFile:
    return PullRequestFile(
        path=str(payload["filename"]),
        status=str(payload.get("status") or ""),
        additions=int(payload.get("additions") or 0),
        deletions=int(payload.get("deletions") or 0),
    )


def _log_excerpt(text: str) -> str:
    """Cut a job log down to what leads up to its last error.

    The steps that still run after a failure add many lines that say nothing
    about it, so the end of the log alone could miss the error.
    """
    text = _LOG_TIMESTAMP.sub("", text)
    error = text.rfind(_LOG_ERROR)
    end = len(text) if error < 0 else text.find("\n", error) + 1 or len(text)
    return text[max(0, end - MAX_LOG_CHARS) : end].strip()


def _documents(text: str) -> list[Any]:
    """Read the JSON documents `gh api --paginate` prints one after another."""
    decoder = json.JSONDecoder()
    documents: list[Any] = []
    position = 0
    while position < len(text):
        if text[position].isspace():
            position += 1
            continue
        document, position = decoder.raw_decode(text, position)
        documents.append(document)
    return documents


def _pages(text: str, key: str | None = None) -> list[JsonObject]:
    """Join the JSON arrays `gh api --paginate` prints one after another.

    With a `key`, every page is an object that holds its array under it.
    """
    return [item for page in _documents(text) for item in (page[key] if key else page)]


def _review_thread(payload: JsonObject) -> ReviewThread:
    comments = (payload.get("comments") or {}).get("nodes") or []
    first = (comments[0].get("author") or {}) if comments else {}
    return ReviewThread(
        id=str(payload["id"]),
        resolved=bool(payload.get("isResolved")),
        bot=first.get("__typename") == "Bot",
        comments=frozenset(
            int(comment["databaseId"])
            for comment in comments
            if comment.get("databaseId") is not None
        ),
    )


_REVIEW_THREADS = """
query($owner: String!, $name: String!, $number: Int!, $endCursor: String) {
  repository(owner: $owner, name: $name) {
    pullRequest(number: $number) {
      reviewThreads(first: 100, after: $endCursor) {
        nodes {
          id
          isResolved
          comments(first: 100) { nodes { databaseId author { __typename } } }
        }
        pageInfo { hasNextPage endCursor }
      }
    }
  }
}
"""


def _repeatable(arguments: tuple[str, ...], fields: JsonObject | None) -> bool:
    """Whether doing a request twice does no harm.

    A POST can create a second comment, and a PUT merges, which GitHub refuses
    the second time. The GraphQL mutations in use set a state, so they repeat.
    """
    if "graphql" in arguments:
        return True
    if "--method" in arguments:
        method = arguments[arguments.index("--method") + 1]
    else:
        method = "POST" if fields is not None or "--raw-field" in arguments else "GET"
    return method in _REPEATABLE_METHODS


class GitHub:
    """Read and write GitHub issues and pull requests with `gh`.

    `gh` authenticates as the account: with the variables it gives for each
    repository, or else with `GH_TOKEN` or its own stored login.
    """

    def __init__(self, account: Account, timeout: int = 60) -> None:
        self.account = account
        self.host = account.host
        self.timeout = timeout

    def current_user(self) -> str:
        """Return the login authenticated by GH_TOKEN or the stored gh login."""
        payload = json.loads(self._api("user", "user"))
        return str(payload["login"])

    def issue_details(self, reference: IssueReference) -> Issue:
        """Read an issue without its comments."""
        path = f"repos/{reference.slug}/issues/{reference.number}"
        payload = json.loads(self._api(reference.slug, path))
        labels = tuple(
            str(label["name"] if isinstance(label, dict) else label)
            for label in payload.get("labels") or []
        )
        return Issue(
            reference,
            str(payload["title"]),
            str(payload.get("body") or ""),
            (),
            labels,
            payload.get("state", "open") == "open",
        )

    def issue_comments(self, reference: IssueReference) -> tuple[Comment, ...]:
        """Read an issue's conversation comments."""
        path = f"repos/{reference.slug}/issues/{reference.number}/comments"
        return self._comments(reference.slug, path, "conversation")

    def issue(self, reference: IssueReference) -> Issue:
        """Read an issue with all of its comments."""
        return replace(
            self.issue_details(reference), comments=self.issue_comments(reference)
        )

    def pull_requests(self, slug: str) -> tuple[PullRequest, ...]:
        """List the repository's open pull requests."""
        payloads = _pages(
            self._api(
                slug,
                "--paginate",
                f"repos/{slug}/pulls?state=open&per_page=100",
            )
        )
        return tuple(_pull_request(payload) for payload in payloads)

    def pull_requests_for_commit(self, slug: str, sha: str) -> tuple[PullRequest, ...]:
        """Return the pull requests GitHub associates with a commit."""
        payloads = _pages(
            self._api(
                slug,
                "--paginate",
                f"repos/{slug}/commits/{sha}/pulls?per_page=100",
            )
        )
        return tuple(_pull_request(payload) for payload in payloads)

    def contents(self, slug: str, path: str, branch: str) -> bytes:
        """Read and base64-decode one file from a branch.

        GitHub breaks the base64 into lines, which are joined before the strict
        decode that still refuses any other character.
        """
        payload = json.loads(
            self._api(
                slug,
                f"repos/{slug}/contents/{path}?ref={branch}",
            )
        )
        if payload.get("encoding") != "base64" or not isinstance(
            payload.get("content"), str
        ):
            raise GitError(f"GitHub returned no base64 contents for {path}.")
        try:
            encoded = "".join(payload["content"].split())
            return base64.b64decode(encoded, validate=True)
        except (binascii.Error, ValueError) as error:
            raise GitError(
                f"GitHub returned invalid base64 contents for {path}."
            ) from error

    def languages(self, slug: str) -> dict[str, int]:
        """Return the bytes of code GitHub counts in each language of a repository."""
        payload = json.loads(self._api(slug, f"repos/{slug}/languages"))
        return {
            str(language): size
            for language, size in payload.items()
            if isinstance(size, int)
        }

    def tree(self, slug: str, branch: str) -> tuple[str, ...]:
        """Return the path of every file on a branch, as far as GitHub lists them."""
        payload = json.loads(
            self._api(slug, f"repos/{slug}/git/trees/{branch}?recursive=1")
        )
        return tuple(
            str(entry["path"])
            for entry in payload.get("tree", [])
            if entry.get("type") == "blob"
        )

    def latest_commit(self, slug: str, branch: str) -> str:
        """Return the commit at the head of a branch."""
        payload = json.loads(self._api(slug, f"repos/{slug}/branches/{branch}"))
        return str(payload["commit"]["sha"])

    def labelled_issues(
        self, slug: str, label: str, state: str = "open"
    ) -> tuple[LabelledIssue, ...]:
        """Return the issues that carry a label, oldest first.

        `state` is `open`, `closed`, or `all`. GitHub lists pull requests as
        issues too; they are left out.
        """
        payloads = _pages(
            self._api(
                slug,
                "--paginate",
                "--method",
                "GET",
                f"repos/{slug}/issues",
                "--raw-field",
                f"state={state}",
                "--raw-field",
                f"labels={label}",
                "--raw-field",
                "per_page=100",
            )
        )
        issues = [
            _labelled_issue(payload, self.host)
            for payload in payloads
            if "pull_request" not in payload
        ]
        return tuple(sorted(issues, key=lambda issue: issue.reference.number))

    def organisation_issues(
        self, organisation: str, label: str
    ) -> tuple[LabelledIssue, ...]:
        """Search every visible repository of an organisation for open issues."""
        payloads = _pages(
            self._api(
                organisation,
                "--paginate",
                "--method",
                "GET",
                "search/issues",
                "--raw-field",
                f'q=org:{organisation} label:"{label}" is:issue is:open',
                "--raw-field",
                "per_page=100",
            ),
            "items",
        )
        return tuple(
            _labelled_issue(payload, self.host)
            for payload in payloads
            if "pull_request" not in payload
        )

    def open_blocking_issues(
        self, reference: IssueReference
    ) -> tuple[IssueReference, ...]:
        """Return an issue's blocking issues that are still open."""
        path = (
            f"repos/{reference.slug}/issues/{reference.number}/dependencies/blocked_by"
        )
        payloads = _pages(
            self._api(
                reference.slug,
                "--paginate",
                "--method",
                "GET",
                path,
                "--raw-field",
                "per_page=100",
            )
        )
        return tuple(
            IssueReference.parse(str(payload["html_url"]), self.host)
            for payload in payloads
            if payload.get("state") == "open"
        )

    def create_issue(self, slug: str, title: str, body: str) -> IssueReference:
        """Open an issue and return its reference."""
        payload = json.loads(
            self._api(
                slug,
                "--method",
                "POST",
                f"repos/{slug}/issues",
                fields={"title": title, "body": body},
            )
        )
        return IssueReference.from_slug(slug, int(payload["number"]), self.host)

    def close_issue(self, slug: str, number: int) -> None:
        """Close an issue without deleting it."""
        self._api(
            slug,
            "--method",
            "PATCH",
            f"repos/{slug}/issues/{number}",
            fields={"state": "closed"},
        )

    def add_comment(self, slug: str, number: int, body: str) -> int:
        """Add a conversation comment to an issue or pull request; return its id."""
        payload = json.loads(
            self._api(
                slug,
                "--method",
                "POST",
                f"repos/{slug}/issues/{number}/comments",
                fields={"body": body},
            )
        )
        return int(payload["id"])

    def edit_comment(self, slug: str, comment_id: int, body: str) -> None:
        """Replace the text of a conversation comment, which notifies no one."""
        self._api(
            slug,
            "--method",
            "PATCH",
            f"repos/{slug}/issues/comments/{comment_id}",
            fields={"body": body},
        )

    def add_label(self, slug: str, number: int, label: str) -> None:
        """Put a label on an issue; GitHub creates a label the repository lacks."""
        self._api(
            slug,
            "--method",
            "POST",
            f"repos/{slug}/issues/{number}/labels",
            "--raw-field",
            f"labels[]={label}",
        )

    def remove_label(self, slug: str, number: int, label: str) -> None:
        """Take a label off an issue."""
        name = urllib.parse.quote(label, safe="")
        self._api(
            slug,
            "--method",
            "DELETE",
            f"repos/{slug}/issues/{number}/labels/{name}",
        )

    def reply_in_thread(
        self, slug: str, number: int, comment_id: int, body: str
    ) -> None:
        """Reply in the thread of a comment on a file of a pull request."""
        self._api(
            slug,
            "--method",
            "POST",
            f"repos/{slug}/pulls/{number}/comments/{comment_id}/replies",
            fields={"body": body},
        )

    def add_review(
        self,
        slug: str,
        number: int,
        commit: str,
        comments: Sequence[tuple[str, int, str]],
    ) -> tuple[Comment, ...]:
        """Comment on lines of a pull request in one review; return its comments.

        Each comment is a path, a line of the file at `commit`, and a text.
        Grouped in one review, they notify once.
        """
        payload = json.loads(
            self._api(
                slug,
                "--method",
                "POST",
                f"repos/{slug}/pulls/{number}/reviews",
                fields={
                    "commit_id": commit,
                    "event": "COMMENT",
                    "comments": [
                        {"path": path, "line": line, "side": "RIGHT", "body": body}
                        for path, line, body in comments
                    ],
                },
            )
        )
        return self._comments(
            slug,
            f"repos/{slug}/pulls/{number}/reviews/{payload['id']}/comments",
            "review_comment",
        )

    def edit_review_comment(self, slug: str, comment_id: int, body: str) -> None:
        """Replace the text of a comment on a file of a pull request."""
        self._api(
            slug,
            "--method",
            "PATCH",
            f"repos/{slug}/pulls/comments/{comment_id}",
            fields={"body": body},
        )

    def review_threads(self, slug: str, number: int) -> tuple[ReviewThread, ...]:
        """Read a pull request's threads of comments on files.

        REST does not show threads, so this goes through GraphQL.
        """
        owner, name = slug.split("/", 1)
        pages = _documents(
            self._api(
                slug,
                "graphql",
                "--paginate",
                "--raw-field",
                f"query={_REVIEW_THREADS}",
                "--raw-field",
                f"owner={owner}",
                "--raw-field",
                f"name={name}",
                "--field",
                f"number={number}",
            )
        )
        return tuple(
            _review_thread(thread)
            for page in pages
            for thread in page["data"]["repository"]["pullRequest"]["reviewThreads"][
                "nodes"
            ]
        )

    def resolve_thread(self, slug: str, thread: ReviewThread) -> None:
        """Mark a thread of comments on a file as resolved."""
        self._api(
            slug,
            "graphql",
            "--raw-field",
            "query=mutation($id: ID!) { resolveReviewThread(input: {threadId: $id}) "
            "{ thread { id } } }",
            "--raw-field",
            f"id={thread.id}",
        )

    def find_pull_request(self, slug: str, branch: str) -> PullRequest | None:
        """Return the open pull request for a branch of the repository, if any."""
        owner = slug.split("/", 1)[0]
        found = _pages(
            self._api(
                slug,
                "--method",
                "GET",
                f"repos/{slug}/pulls",
                "--raw-field",
                f"head={owner}:{branch}",
                "--raw-field",
                "state=open",
            )
        )
        return _pull_request(found[0]) if found else None

    def read_pull_request(self, slug: str, number: int) -> PullRequest:
        """Read one pull request, open or not."""
        return _pull_request(self._pull_request_payload(slug, number))

    def pull_request_state(self, slug: str, number: int) -> PullRequestState:
        """Return whether a pull request is open, closed, or merged."""
        payload = self._pull_request_payload(slug, number)
        if payload.get("merged_at") is not None:
            return "merged"
        return cast(PullRequestState, payload["state"])

    def pull_request_files(self, slug: str, number: int) -> tuple[PullRequestFile, ...]:
        """Read every file the pull request changed, with its line counts."""
        path = f"repos/{slug}/pulls/{number}/files?per_page=100"
        payloads = _pages(self._api(slug, "--paginate", path))
        return tuple(_pull_request_file(payload) for payload in payloads)

    def create_pull_request(
        self,
        slug: str,
        *,
        branch: str,
        base: str,
        title: str,
        body: str,
        draft: bool = True,
    ) -> PullRequest:
        """Open a pull request from a pushed branch, as a draft by default."""
        payload = json.loads(
            self._api(
                slug,
                "--method",
                "POST",
                f"repos/{slug}/pulls",
                fields={
                    "title": title,
                    "head": branch,
                    "base": base,
                    "body": body,
                    "draft": draft,
                },
            )
        )
        return _pull_request(payload)

    def close_pull_request(self, slug: str, number: int) -> None:
        """Close a pull request without merging it."""
        self._api(
            slug,
            "--method",
            "PATCH",
            f"repos/{slug}/pulls/{number}",
            fields={"state": "closed"},
        )

    def merge_pull_request(
        self, slug: str, number: int, title: str, head_commit: str
    ) -> None:
        """Squash-merge a pull request, titling its commit like the pull request.

        GitHub merges only while `head_commit` is the pull request's head, so a
        commit pushed after it was checked is never merged unseen. A refusal,
        that one or a branch that is not mergeable, is raised as a `GitError`.
        """
        self._api(
            slug,
            "--method",
            "PUT",
            f"repos/{slug}/pulls/{number}/merge",
            fields={
                "merge_method": "squash",
                "commit_title": title,
                "sha": head_commit,
            },
        )

    def set_draft(self, slug: str, pull_request: PullRequest, draft: bool) -> None:
        """Turn a pull request into a draft, or mark it ready for review.

        The REST API cannot do either, so this goes through GraphQL.
        """
        mutation = (
            "convertPullRequestToDraft" if draft else "markPullRequestReadyForReview"
        )
        self._api(
            slug,
            "graphql",
            "--raw-field",
            f"query=mutation($id: ID!) {{ {mutation}(input: {{pullRequestId: $id}}) "
            "{ clientMutationId } }",
            "--raw-field",
            f"id={pull_request.node_id}",
        )

    def pull_request_comments(self, slug: str, number: int) -> tuple[Comment, ...]:
        """Read conversation comments, file comments, and review summaries.

        The three kinds come from separate endpoints, so they are read at once.
        """
        sources = (
            (f"repos/{slug}/issues/{number}/comments", "conversation"),
            (f"repos/{slug}/pulls/{number}/comments", "review_comment"),
            (f"repos/{slug}/pulls/{number}/reviews", "review"),
        )
        with ThreadPoolExecutor(max_workers=len(sources)) as pool:
            pages = pool.map(lambda source: self._comments(slug, *source), sources)
            comments = [comment for page in pages for comment in page]
        return tuple(comment for comment in comments if comment.body.strip())

    def reviews(self, slug: str, number: int) -> tuple[Comment, ...]:
        """Read every review summary of a pull request, each with its state.

        A review that asks for changes counts whether or not it says why, so
        this leaves out none, unlike `pull_request_comments`.
        """
        return self._comments(slug, f"repos/{slug}/pulls/{number}/reviews", "review")

    def checks(self, slug: str, commit: str) -> tuple[Check, ...]:
        """Read every check on a commit: its runs and its latest statuses.

        A status carries no Actions log, so `actions` stays False for it.
        """
        check_runs = _pages(
            self._api(
                slug,
                "--paginate",
                f"repos/{slug}/commits/{commit}/check-runs?per_page=100",
            ),
            "check_runs",
        )
        statuses = _pages(
            self._api(
                slug,
                "--paginate",
                f"repos/{slug}/commits/{commit}/statuses?per_page=100",
            )
        )
        return (
            *(_check(payload) for payload in check_runs),
            *_commit_statuses(statuses),
        )

    def check_log(self, slug: str, check: Check) -> str:
        """Return the part of a GitHub Actions job's log that shows its error."""
        return _log_excerpt(
            self._api(slug, f"repos/{slug}/actions/jobs/{check.id}/logs")
        )

    def _pull_request_payload(self, slug: str, number: int) -> JsonObject:
        return json.loads(
            self._api(slug, "--method", "GET", f"repos/{slug}/pulls/{number}")
        )

    def _comments(self, slug: str, path: str, kind: str) -> tuple[Comment, ...]:
        payloads = _pages(self._api(slug, "--paginate", f"{path}?per_page=100"))
        return tuple(_comment(payload, kind) for payload in payloads)

    def _api(self, slug: str, *arguments: str, fields: JsonObject | None = None) -> str:
        """Run `gh api` with the account's credentials for a repository.

        `fields` go as the JSON request body on standard input, so a long
        text, such as a comment holding a plan, never meets the operating
        system's limit on the length of an argument. A passing failure is
        retried, as far as `_repeatable` allows.
        """
        try:
            return retried(
                lambda: run(
                    [
                        "gh",
                        "api",
                        *self.host.hostname_arguments,
                        "--header",
                        "Accept: application/vnd.github+json",
                        *arguments,
                        *(["--input", "-"] if fields is not None else []),
                    ],
                    timeout=self.timeout,
                    # Asked for each attempt: a token may expire during the waits.
                    environment=self.account.environment(slug),
                    stdin=None if fields is None else json.dumps(fields),
                ),
                repeatable=_repeatable(arguments, fields),
            )
        except GitError as error:
            if "(HTTP 404)" in str(error):
                raise NotFoundError(str(error)) from error
            raise
