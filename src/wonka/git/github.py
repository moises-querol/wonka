"""GitHub issues, comments, and pull requests through the GitHub CLI."""

from __future__ import annotations

import base64
import binascii
import json
import re
import urllib.parse
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from typing import Any, cast

from wonka.git import payloads as parse
from wonka.git.account import Account
from wonka.git.merging import Merging
from wonka.git.payloads import JsonObject
from wonka.git.process import GitError, NotFoundError, retried, run
from wonka.git.pushes import Pushes
from wonka.git.records import (
    Check,
    Comment,
    Issue,
    IssueReference,
    LabelledIssue,
    PullRequest,
    PullRequestFile,
    PullRequestState,
    PullRequestTimes,
    ReviewThread,
    Terms,
)
from wonka.git.required_checks import RequiredChecks
from wonka.git.webhook import DELIVERY_HEADER, EVENT_HEADER, SIGNATURE_HEADER, signed

# Where each kind of comment takes reactions; a review summary takes none.
_REACTION_ENDPOINTS = {
    "conversation": "issues/comments",
    "review_comment": "pulls/comments",
}
_REPEATABLE_METHODS = {"GET", "PATCH", "DELETE"}
_LOG_TIMESTAMP = re.compile(r"^\d{4}-\d\d-\d\dT[\d:.]+Z ", re.MULTILINE)
_LOG_ERROR = "##[error]"
MAX_LOG_CHARS = 4000


def _log_excerpt(text: str) -> str:
    """Cut a job log down to what leads up to its last error.

    The steps that still run after a failure add many lines that say nothing
    about it, so the end of the log alone could miss the error.
    """
    text = _LOG_TIMESTAMP.sub("", text)
    error = text.rfind(_LOG_ERROR)
    end = len(text) if error < 0 else text.find("\n", error) + 1 or len(text)
    return text[max(0, end - MAX_LOG_CHARS) : end].strip()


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
    the second time. The GraphQL mutations in use set a state, so they repeat,
    except joining a merge queue, which GitHub refuses once it is queued.
    """
    if "graphql" in arguments:
        return not any("enqueuePullRequest" in argument for argument in arguments)
    if "--method" in arguments:
        method = arguments[arguments.index("--method") + 1]
    else:
        method = "POST" if fields is not None or "--raw-field" in arguments else "GET"
    return method in _REPEATABLE_METHODS


class GitHub(Merging, Pushes, RequiredChecks):
    """Read and write GitHub issues and pull requests with `gh`.

    `gh` authenticates as the account: with the variables it gives for each
    repository, or else with `GH_TOKEN` or its own stored login.
    """

    def __init__(self, account: Account, timeout: int = 60) -> None:
        self.account = account
        self.host = account.host
        self.timeout = timeout

    terms = Terms(host="GitHub")
    event_header = EVENT_HEADER
    signature_header = SIGNATURE_HEADER
    delivery_header = DELIVERY_HEADER

    def signed(self, secret: str, body: bytes, signature: str) -> bool:
        """Whether a delivery's signature is the body's HMAC under the secret."""
        return signed(secret, body, signature)

    def webhook_branch(self, payload: dict[str, Any]) -> str:
        """Return the head branch of the pull request a delivery payload names."""
        request = payload.get("pull_request") or {}
        return str((request.get("head") or {}).get("ref") or "")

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
            str(payload.get("created_at") or ""),
            str((payload.get("user") or {}).get("login") or ""),
            str(payload.get("author_association") or ""),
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
        payloads = parse.pages(
            self._api(
                slug,
                "--paginate",
                f"repos/{slug}/pulls?state=open&per_page=100",
            )
        )
        return tuple(parse.pull_request(payload) for payload in payloads)

    def pull_requests_for_commit(self, slug: str, sha: str) -> tuple[PullRequest, ...]:
        """Return the pull requests GitHub associates with a commit."""
        payloads = parse.pages(
            self._api(
                slug,
                "--paginate",
                f"repos/{slug}/commits/{sha}/pulls?per_page=100",
            )
        )
        return tuple(parse.pull_request(payload) for payload in payloads)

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

    def root_entries(self, slug: str, branch: str) -> dict[str, tuple[str, str, int]]:
        """Return the mode, git hash, and size of each entry at a branch's root."""
        payload = json.loads(self._api(slug, f"repos/{slug}/git/trees/{branch}"))
        return {
            str(entry["path"]): (
                str(entry.get("mode", "")),
                str(entry.get("sha", "")),
                int(entry.get("size") or 0),
            )
            for entry in payload.get("tree", [])
        }

    def blob(self, slug: str, sha: str) -> bytes:
        """Read and base64-decode one file's content by its git hash."""
        payload = json.loads(self._api(slug, f"repos/{slug}/git/blobs/{sha}"))
        try:
            return base64.b64decode("".join(str(payload["content"]).split()))
        except (KeyError, binascii.Error, ValueError) as error:
            raise GitError(f"GitHub returned no contents for blob {sha}.") from error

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
        payloads = parse.pages(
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
            parse.labelled_issue(payload, self.host)
            for payload in payloads
            if "pull_request" not in payload
        ]
        return tuple(sorted(issues, key=lambda issue: issue.reference.number))

    def organisation_issues(
        self, organisation: str, label: str
    ) -> tuple[LabelledIssue, ...]:
        """Search every visible repository of an organisation for open issues."""
        payloads = parse.pages(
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
            parse.labelled_issue(payload, self.host)
            for payload in payloads
            if "pull_request" not in payload
        )

    def open_blocking_issues(
        self, reference: IssueReference
    ) -> tuple[IssueReference, ...]:
        """Return an issue's blocking issues that are still open."""
        return tuple(
            issue.reference for issue in self.blocked_by(reference) if issue.open
        )

    def blocked_by(self, reference: IssueReference) -> tuple[LabelledIssue, ...]:
        """Return every issue that blocks an issue, open or closed."""
        return self._issue_list(reference, "dependencies/blocked_by")

    def sub_issues(self, parent: IssueReference) -> tuple[LabelledIssue, ...]:
        """Return an issue's sub-issues, open or closed, in GitHub's order."""
        return self._issue_list(parent, "sub_issues")

    def issue_id(self, reference: IssueReference) -> int:
        """Return an issue's numeric id, which links between issues name."""
        path = f"repos/{reference.slug}/issues/{reference.number}"
        return int(json.loads(self._api(reference.slug, path))["id"])

    def add_sub_issue(self, parent: IssueReference, sub_issue_id: int) -> None:
        """Make the issue with id `sub_issue_id` a sub-issue of `parent`.

        It may be in another repository; GitHub refuses one that already has
        a parent.
        """
        self._api(
            parent.slug,
            "--method",
            "POST",
            f"repos/{parent.slug}/issues/{parent.number}/sub_issues",
            fields={"sub_issue_id": sub_issue_id},
        )

    def add_blocked_by(self, reference: IssueReference, blocker_id: int) -> None:
        """Mark an issue as blocked by the issue with id `blocker_id`."""
        self._api(
            reference.slug,
            "--method",
            "POST",
            f"repos/{reference.slug}/issues/{reference.number}/dependencies/blocked_by",
            fields={"issue_id": blocker_id},
        )

    def repository_access(self, slug: str) -> tuple[bool, frozenset[str]]:
        """Return whether a repository takes issues, and the roles it grants.

        The roles are those GitHub names for the token's user, such as
        `triage` or `push`; an App's installation token is shown none.
        """
        payload = json.loads(self._api(slug, f"repos/{slug}"))
        granted = payload.get("permissions") or {}
        roles = frozenset(str(role) for role, held in granted.items() if held)
        return bool(payload.get("has_issues", True)), roles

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

    def comment_updated_at(self, slug: str, comment_id: int) -> str:
        """Return when a conversation comment last changed, by GitHub's clock."""
        payload = json.loads(
            self._api(slug, f"repos/{slug}/issues/comments/{comment_id}")
        )
        return str(payload["updated_at"])

    def add_reaction(self, slug: str, comment: Comment, content: str = "+1") -> None:
        """React to a comment; a review summary cannot take a reaction, so it
        gets none. GitHub keeps one of each reaction, so a repeat changes nothing.
        """
        endpoint = _REACTION_ENDPOINTS.get(comment.kind)
        if endpoint is None:
            return
        self._api(
            slug,
            "--method",
            "POST",
            f"repos/{slug}/{endpoint}/{comment.id}/reactions",
            fields={"content": content},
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

    def review_threads(self, slug: str, number: int) -> tuple[ReviewThread, ...]:
        """Read a pull request's threads of comments on files.

        REST does not show threads, so this goes through GraphQL.
        """
        owner, name = slug.split("/", 1)
        pages = parse.documents(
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
            parse.review_thread(thread)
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
        found = parse.pages(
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
        return parse.pull_request(found[0]) if found else None

    def read_pull_request(self, slug: str, number: int) -> PullRequest:
        """Read one pull request, open or not."""
        return parse.pull_request(self._pull_request_payload(slug, number))

    def pull_request_state(self, slug: str, number: int) -> PullRequestState:
        """Return whether a pull request is open, closed, or merged."""
        payload = self._pull_request_payload(slug, number)
        if payload.get("merged_at") is not None:
            return "merged"
        return cast(PullRequestState, payload["state"])

    def pull_request_times(self, slug: str, number: int) -> PullRequestTimes:
        """Return how a pull request stands, and when it opened and ended."""
        payload = self._pull_request_payload(slug, number)
        if payload.get("merged_at") is not None:
            return PullRequestTimes(
                "merged", str(payload["created_at"]), str(payload["merged_at"])
            )
        state = cast(PullRequestState, payload["state"])
        ended = payload.get("closed_at") if state == "closed" else None
        return PullRequestTimes(
            state, str(payload["created_at"]), None if ended is None else str(ended)
        )

    def pull_request_files(self, slug: str, number: int) -> tuple[PullRequestFile, ...]:
        """Read every file the pull request changed, with its line counts."""
        path = f"repos/{slug}/pulls/{number}/files?per_page=100"
        payloads = parse.pages(self._api(slug, "--paginate", path))
        return tuple(parse.pull_request_file(payload) for payload in payloads)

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
        return parse.pull_request(payload)

    def pull_request_body(self, slug: str, number: int) -> str:
        """Return a pull request's description, empty when it has none."""
        return str(self._pull_request_payload(slug, number).get("body") or "")

    def edit_pull_request_body(self, slug: str, number: int, body: str) -> None:
        """Replace a pull request's description."""
        self._api(
            slug,
            "--method",
            "PATCH",
            f"repos/{slug}/pulls/{number}",
            fields={"body": body},
        )

    def close_pull_request(self, slug: str, number: int) -> None:
        """Close a pull request without merging it."""
        self._api(
            slug,
            "--method",
            "PATCH",
            f"repos/{slug}/pulls/{number}",
            fields={"state": "closed"},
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
            f"id={pull_request.external_id}",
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

        A commit status carries no CI log, so `has_log` stays False for it.
        """
        check_runs = parse.pages(
            self._api(
                slug,
                "--paginate",
                f"repos/{slug}/commits/{commit}/check-runs?per_page=100",
            ),
            "check_runs",
        )
        statuses = parse.pages(
            self._api(
                slug,
                "--paginate",
                f"repos/{slug}/commits/{commit}/statuses?per_page=100",
            )
        )
        return (
            *(parse.check(payload) for payload in check_runs),
            *parse.commit_statuses(statuses),
        )

    def why_never_started(self, slug: str, check: Check) -> str | None:
        """Say why GitHub never started a failed Actions job; None if it started.

        A job that never started has no steps, and only its annotations say why,
        so the reason is empty when it has none. Raises `GitError` when the steps
        or the annotations cannot be read.
        """
        steps = json.loads(
            self._api(slug, f"repos/{slug}/actions/jobs/{check.id}")
        ).get("steps")
        if steps is None:
            raise GitError(f"GitHub lists no steps for the job {check.name!r}")
        if steps:
            return None
        annotations = parse.pages(
            self._api(
                slug,
                "--paginate",
                f"repos/{slug}/check-runs/{check.id}/annotations?per_page=100",
            )
        )
        messages = (annotation.get("message") for annotation in annotations)
        return "\n".join(str(message) for message in messages if message)

    def check_log(self, slug: str, check: Check) -> str:
        """Return the part of a GitHub Actions job's log that shows its error."""
        return _log_excerpt(
            self._api(slug, f"repos/{slug}/actions/jobs/{check.id}/logs")
        )

    def _pull_request_payload(self, slug: str, number: int) -> JsonObject:
        return json.loads(
            self._api(slug, "--method", "GET", f"repos/{slug}/pulls/{number}")
        )

    def _issue_list(
        self, reference: IssueReference, endpoint: str
    ) -> tuple[LabelledIssue, ...]:
        """List the issues an issue's `endpoint`, under its own path, links to."""
        path = f"repos/{reference.slug}/issues/{reference.number}/{endpoint}"
        payloads = parse.pages(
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
        return tuple(parse.labelled_issue(payload, self.host) for payload in payloads)

    def _comments(self, slug: str, path: str, kind: str) -> tuple[Comment, ...]:
        payloads = parse.pages(self._api(slug, "--paginate", f"{path}?per_page=100"))
        return tuple(parse.comment(payload, kind) for payload in payloads)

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
