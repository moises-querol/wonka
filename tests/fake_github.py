"""Fakes of the forge and the gh CLI shared by the tests."""

from __future__ import annotations

from dataclasses import replace
from typing import Any, cast

from helpers import ISSUE_URL, PULL_REQUEST_URL

from wonka import settings
from wonka.git import (
    DEFAULT_HOST,
    Account,
    Check,
    Comment,
    GitError,
    Issue,
    IssueReference,
    LabelledIssue,
    MergeQueueState,
    NotFoundError,
    PullRequest,
    PullRequestFile,
    PullRequestTimes,
    Pusher,
    RequiredCheck,
    ReviewThread,
    Terms,
)
from wonka.git.github import PullRequestState
from wonka.git.webhook import (
    DELIVERY_HEADER,
    EVENT_HEADER,
    SIGNATURE_HEADER,
    signed,
)

PASSED = Check(1, "tests", "completed", "success", has_log=True)


SKIPPED = Check(2, "docs", "completed", "skipped")


FAILED = Check(3, "lint", "completed", "failure", has_log=True)


RUNNING = Check(4, "build", "in_progress", None)


PASSED_STATUS = Check(
    5,
    "ci/external",
    "completed",
    "success",
    details_url="https://ci.example.com/statuses/5",
)


FAILED_STATUS = Check(
    6,
    "ci/external",
    "completed",
    "failure",
    summary="Build failed",
    details_url="https://ci.example.com/statuses/6",
)


class FakeGH:
    """Stand-in for `process.run` and `process.attached` in setup tests.

    `auth_status` answers `gh auth status` (a failure means no login),
    `logins` records `gh auth login` calls, and `labels` records
    `gh label create` calls; a name in `existing_labels` makes one fail with
    GitHub's "already exists" message, and an `(label, repository)` pair in
    `errors` fails with that error's message. `gh repo list` names
    `repositories`. This user has no crontab.
    """

    def __init__(self) -> None:
        self.auth_status: Exception | None = None
        self.logins: list[list[str]] = []
        self.labels: list[list[str]] = []
        self.existing_labels: set[str] = set()
        self.calls: list[list[str]] = []
        self.errors: dict[tuple[str, ...], Exception] = {}
        self.repositories: list[str] = []

    def attached(self, arguments: list[str]) -> int:
        self.calls.append(arguments)
        if arguments[:3] == ["gh", "auth", "login"]:
            self.logins.append(arguments)
            return 0
        raise AssertionError(f"unexpected command: {arguments}")

    def run(self, arguments: list[str], **kwargs: object) -> str:
        self.calls.append(arguments)
        if arguments[:3] == ["gh", "auth", "status"]:
            if isinstance(self.auth_status, Exception):
                raise self.auth_status
            return "logged in"
        if arguments[:3] == ["gh", "label", "create"]:
            self.labels.append(arguments)
            name = arguments[3]
            slug = arguments[arguments.index("--repo") + 1]
            failure = self.errors.get((name, slug))
            if isinstance(failure, Exception):
                raise failure
            if name in self.existing_labels:
                raise GitError(f"gh failed: label already exists: {name}")
            return ""
        if arguments[:3] == ["gh", "repo", "list"]:
            return "\n".join(self.repositories)
        if arguments == ["crontab", "-l"]:
            raise GitError("crontab failed: no crontab for user")
        if arguments[:2] == ["gh", "api"]:
            # `GitHub.current_user` asks for the login behind the `gh` session.
            return '{"login": "octocat"}'
        if arguments[1:] == ["--version"]:
            # The doctor's local checks ask each tool for its version.
            return f"{arguments[0]} version 1.2.3\n"
        raise AssertionError(f"unexpected command: {arguments}")


class FakePlanningForge:
    """Serve one issue and no languages, as `wonka plan` reads them."""

    terms = Terms(host="GitHub")

    def __init__(self) -> None:
        self.served: Issue | None = None

    @property
    def account(self) -> Account:
        return settings.github_account()

    def issue(self, reference: IssueReference) -> Issue:
        assert self.served is not None
        return self.served

    def languages(self, slug: str) -> dict[str, int]:
        return {}


class FakeForge:
    terms = Terms(host="GitHub")
    event_header = EVENT_HEADER
    signature_header = SIGNATURE_HEADER
    delivery_header = DELIVERY_HEADER

    def __init__(self) -> None:
        self.host = DEFAULT_HOST
        self._account: Account | None = None
        self.pull_request: PullRequest | None = None
        self.comments: list[Comment] = []
        self.created: list[dict[str, Any]] = []
        self.replies: list[tuple[int, str]] = []
        self.check_runs: list[Check] = []
        self.check_statuses: list[Check] = []
        # Why Actions never started a job, by its id: its annotation, "" for
        # none, or the error of a job that cannot be read.
        self.never_started: dict[int, str | GitError] = {}
        self.logs: dict[int, str] = {}
        self.requested_logs: list[int] = []
        self.checked_commits: list[str] = []
        self.checks_error: GitError | None = None
        # The status checks every branch requires, and the branches asked about.
        self.required: list[RequiredCheck] = []
        self.required_lookups: list[str] = []
        self.labelled: list[LabelledIssue] = []
        self.by_repository: dict[str, list[LabelledIssue]] = {}
        self.searched: list[tuple[str, str]] = []
        self.listing_errors: dict[str, Exception] = {}
        self.search_error: Exception | None = None
        self.listed: list[tuple[str, str]] = []
        self.blocking_issues: dict[int, list[IssueReference]] = {}
        self.blocking_error: GitError | None = None
        self.blocking_lookups: list[IssueReference] = []
        self.drafts: list[bool] = []
        self.merges: list[tuple[int, str, str]] = []
        self.merge_error: GitError | None = None
        # Base branches with a merge queue, and what the queue does.
        self.queue_branches: set[str] = set()
        self.queue_lookup_error: GitError | None = None
        self.queued: list[tuple[int, str]] = []
        self.enqueue_error: GitError | None = None
        self.queue_state = MergeQueueState(queued=True, draft=False, removal=None)
        self.queue_state_error: GitError | None = None
        self.queue_state_lookups: list[int] = []
        self.review_summaries: list[Comment] = []
        self.pull_request_states: dict[int, str] = {}
        self.state_errors: dict[int, Exception] = {}
        self.state_lookups: list[tuple[str, int]] = []
        # When each pull request opened and ended, beyond its state.
        self.pull_request_opened_at = "2026-01-01T00:00:00Z"
        self.pull_request_ended_at = "2026-01-02T00:00:00Z"
        self.current_login = "octocat"
        self.diagnostic_issue = Issue(
            IssueReference.parse(ISSUE_URL),
            "Add a feature",
            "Please add the feature.",
            (),
        )
        self.open_pull_requests: list[PullRequest] = []
        self.pull_requests_by_repository: dict[str, list[PullRequest]] = {}
        self.repository_contents: dict[tuple[str, str, str], bytes] = {}
        # Bytes of code per language, as GitHub counts them.
        self.repository_languages: dict[str, int] = {}
        # Extra paths of the branch's tree, beyond `repository_contents`.
        self.tree_paths: list[str] = []
        # Paths of `repository_contents` that are symbolic links.
        self.links: set[str] = set()
        self.read_failures: dict[str, Exception] = {}
        self.content_reads: list[tuple[str, str, str]] = []
        self.removed_labels: list[tuple[int, str]] = []
        self.closed: list[int] = []
        self.added_labels: list[tuple[int, str]] = []
        self.thread_replies: list[tuple[int, int, str]] = []
        self.on_issue: list[Comment] = []
        self.on_pull_request: list[Comment] = []
        self.posted: dict[int, tuple[int, str]] = {}
        self.edits: list[tuple[int, str]] = []
        # GitHub's clock when the status comment's time is read.
        self.now = "2026-01-01T00:00:00Z"
        # Descriptions edited since their pull request was opened, by number.
        self.bodies: dict[int, str] = {}
        self.threads: list[ReviewThread] = []
        self.resolved: list[str] = []
        self.write_failures: dict[str, GitError] = {}
        self.label_error: GitError | None = None
        self.pull_request_file_list: tuple[PullRequestFile, ...] = ()
        self.file_lookups: list[tuple[str, int]] = []
        self.file_error: Exception | None = None
        self.latest_commit_sha = "a" * 40
        self.latest_commit_error: GitError | None = None
        self.latest_commits: list[tuple[str, str]] = []
        self.checks_by_commit: dict[str, list[Check]] = {}
        self.statuses_by_commit: dict[str, list[Check]] = {}
        self.created_issues: list[dict[str, Any]] = []
        self.issues: dict[int, Issue] = {}
        self.issue_labels: dict[int, set[str]] = {}
        # Issue numbers whose details or comments were read, one per call.
        self.detail_reads: list[int] = []
        self.comment_reads: list[int] = []
        self.comments_on_number: dict[int, list[Comment]] = {}
        self.closed_issue_numbers: list[int] = []
        self.closed_labelled: list[LabelledIssue] = []
        self.pull_requests_by_commit: dict[str, list[PullRequest]] = {}
        self.reactions: list[tuple[str, int, str]] = []
        # Whether an issue `create_issue` files shows in the labelled listing,
        # as a marker issue does once it is labelled; a sub-issue never does.
        self.filed_issues_listed = True
        # Sub-issues and blocked-by links, by issue number; an issue's id is
        # 10000 more than its number.
        self.sub_issue_links: dict[int, list[int]] = {}
        # The parents whose sub-issues were listed, and the issues whose ids
        # were looked up, in order.
        self.sub_issue_listings: list[IssueReference] = []
        self.issue_id_lookups: list[IssueReference] = []
        self.blocked_by_links: dict[int, list[int]] = {}
        # Who pushed each commit, and the role of each login, in lower case.
        self.pushers: dict[str, Pusher] = {}
        self.associations: dict[str, str] = {}
        self.pusher_lookups: list[str] = []
        self.repository_settings: dict[str, object] = {
            "has_issues": True,
            "permissions": {"pull": True, "triage": True, "push": True},
        }

    @property
    def account(self) -> Account:
        return self._account if self._account is not None else settings.github_account()

    @account.setter
    def account(self, account: Account) -> None:
        self._account = account

    def signed(self, secret: str, body: bytes, signature: str) -> bool:
        return signed(secret, body, signature)

    def webhook_branch(self, payload: dict[str, Any]) -> str:
        request = payload.get("pull_request") or {}
        return str((request.get("head") or {}).get("ref") or "")

    def current_user(self) -> str:
        if "identity" in self.read_failures:
            raise self.read_failures["identity"]
        return self.current_login

    def issue_details(self, reference: IssueReference) -> Issue:
        self.detail_reads.append(reference.number)
        if "issue" in self.read_failures:
            raise self.read_failures["issue"]
        issue = self.issues.get(reference.number, self.diagnostic_issue)
        labels = self.issue_labels.get(reference.number)
        return (
            replace(issue, labels=tuple(sorted(labels)))
            if labels is not None
            else issue
        )

    def issue(self, reference: IssueReference) -> Issue:
        return replace(
            self.issue_details(reference), comments=self.issue_comments(reference)
        )

    def issue_comments(self, reference: IssueReference) -> tuple[Comment, ...]:
        self.comment_reads.append(reference.number)
        if "comments" in self.read_failures:
            raise self.read_failures["comments"]
        return self._comments_on(reference)

    def _comments_on(self, reference: IssueReference) -> tuple[Comment, ...]:
        posted = (
            self.comments_on_number.get(reference.number, [])
            if reference.number in self.issues
            else []
        )
        requests = [*self.open_pull_requests]
        if self.pull_request is not None:
            requests.append(self.pull_request)
        if any(request.number == reference.number for request in requests):
            return (
                *(
                    comment
                    for comment in (*self.comments, *self.on_pull_request)
                    if comment.kind == "conversation"
                ),
                *posted,
            )
        return (*self.comments, *self.on_issue, *posted)

    def pull_requests(self, slug: str) -> tuple[PullRequest, ...]:
        if "pull_requests" in self.read_failures:
            raise self.read_failures["pull_requests"]
        return tuple(
            self.pull_requests_by_repository.get(slug, self.open_pull_requests)
        )

    def contents(self, slug: str, path: str, branch: str) -> bytes:
        self.content_reads.append((slug, path, branch))
        if "contents" in self.read_failures:
            raise self.read_failures["contents"]
        try:
            return self.repository_contents[(slug, path, branch)]
        except KeyError:
            raise NotFoundError(f"gh failed: HTTP 404: {path} not found") from None

    def languages(self, slug: str) -> dict[str, int]:
        if "languages" in self.read_failures:
            raise self.read_failures["languages"]
        return dict(self.repository_languages)

    def tree(self, slug: str, branch: str) -> tuple[str, ...]:
        if "tree" in self.read_failures:
            raise self.read_failures["tree"]
        files = [
            path
            for (owner, path, ref) in self.repository_contents
            if owner == slug and ref == branch
        ]
        return (*files, *self.tree_paths)

    def root_entries(self, slug: str, branch: str) -> dict[str, tuple[str, str, int]]:
        """List the root's files of `repository_contents`; `links` are links."""
        if "tree" in self.read_failures:
            raise self.read_failures["tree"]
        return {
            path: (
                "120000" if path in self.links else "100644",
                f"blob-of-{path}",
                len(content),
            )
            for (owner, path, ref), content in self.repository_contents.items()
            if owner == slug and ref == branch and "/" not in path
        }

    def blob(self, slug: str, sha: str) -> bytes:
        path = sha.removeprefix("blob-of-")
        return next(
            content
            for (owner, name, _), content in self.repository_contents.items()
            if owner == slug and name == path
        )

    def labelled_issues(
        self, slug: str, label: str, state: str = "open"
    ) -> tuple[LabelledIssue, ...]:
        self.listed.append((slug, label))
        if slug in self.listing_errors:
            raise self.listing_errors[slug]
        open_issues = [
            self._listed(issue, True)
            for issue in self.by_repository.get(slug, self.labelled)
        ]
        closed = [self._listed(issue, False) for issue in self.closed_labelled]
        if state == "closed":
            return tuple(closed)
        if state == "all":
            return (*open_issues, *closed)
        return tuple(open_issues)

    def _listed(self, issue: LabelledIssue, is_open: bool) -> LabelledIssue:
        """Describe an issue as a listing does: its body, state, comment count."""
        number = issue.reference.number
        return replace(
            issue,
            body=self.issues.get(number, self.diagnostic_issue).body,
            open=is_open,
            comments=len(self._comments_on(issue.reference)),
        )

    def organisation_issues(
        self, organisation: str, label: str
    ) -> tuple[LabelledIssue, ...]:
        self.searched.append((organisation, label))
        if self.search_error:
            raise self.search_error
        return tuple(self.labelled)

    def open_blocking_issues(
        self, reference: IssueReference
    ) -> tuple[IssueReference, ...]:
        self.blocking_lookups.append(reference)
        if self.blocking_error:
            raise self.blocking_error
        linked = [issue.reference for issue in self.blocked_by(reference) if issue.open]
        return (*self.blocking_issues.get(reference.number, []), *linked)

    def blocked_by(self, reference: IssueReference) -> tuple[LabelledIssue, ...]:
        return self._linked(reference, self.blocked_by_links.get(reference.number, []))

    def sub_issues(self, parent: IssueReference) -> tuple[LabelledIssue, ...]:
        self.sub_issue_listings.append(parent)
        if "sub_issues" in self.read_failures:
            raise self.read_failures["sub_issues"]
        return self._linked(parent, self.sub_issue_links.get(parent.number, []))

    def _linked(
        self, reference: IssueReference, numbers: list[int]
    ) -> tuple[LabelledIssue, ...]:
        return tuple(
            LabelledIssue(
                IssueReference.from_slug(reference.slug, number, self.host),
                open=number not in self.closed_issue_numbers,
                labels=tuple(sorted(self.issue_labels.get(number, ()))),
            )
            for number in numbers
        )

    def issue_id(self, reference: IssueReference) -> int:
        self.issue_id_lookups.append(reference)
        return 10000 + reference.number

    def add_sub_issue(self, parent: IssueReference, sub_issue_id: int) -> None:
        if "sub_issue" in self.write_failures:
            raise self.write_failures["sub_issue"]
        links = self.sub_issue_links.setdefault(parent.number, [])
        assert sub_issue_id - 10000 not in links, "GitHub refuses a second parent"
        links.append(sub_issue_id - 10000)

    def add_blocked_by(self, reference: IssueReference, blocker_id: int) -> None:
        links = self.blocked_by_links.setdefault(reference.number, [])
        assert blocker_id - 10000 not in links, "the link is already there"
        links.append(blocker_id - 10000)

    def repository_access(self, slug: str) -> tuple[bool, frozenset[str]]:
        if "repository" in self.read_failures:
            raise self.read_failures["repository"]
        settings = self.repository_settings
        granted = settings.get("permissions") or {}
        assert isinstance(granted, dict)
        roles = frozenset(str(role) for role, held in granted.items() if held)
        return bool(settings.get("has_issues")), roles

    def pusher(self, slug: str, branch: str, commit: str) -> Pusher | None:
        self.pusher_lookups.append(commit)
        return self.pushers.get(commit)

    def association(self, slug: str, login: str) -> str:
        return self.associations.get(login.lower(), "NONE")

    def find_pull_request(self, slug: str, branch: str) -> PullRequest | None:
        found = self.pull_request
        return found if found and found.branch in ("", branch) else None

    def pull_requests_for_commit(self, slug: str, sha: str) -> tuple[PullRequest, ...]:
        return tuple(self.pull_requests_by_commit.get(sha, []))

    def create_issue(self, slug: str, title: str, body: str) -> IssueReference:
        number = max((*self.issues, 99)) + 1
        reference = IssueReference.from_slug(slug, number, self.host)
        self.created_issues.append(
            {"slug": slug, "title": title, "body": body, "reference": reference}
        )
        self.issues[number] = Issue(reference, title, body, (), ())
        if self.filed_issues_listed:
            self.labelled.append(LabelledIssue(reference, title=title))
        return reference

    def close_issue(self, slug: str, number: int) -> None:
        self.closed_issue_numbers.append(number)
        closing = [issue for issue in self.labelled if issue.reference.number == number]
        self.labelled = [
            issue for issue in self.labelled if issue.reference.number != number
        ]
        self.closed_labelled.extend(closing)

    def latest_commit(self, slug: str, branch: str) -> str:
        self.latest_commits.append((slug, branch))
        if self.latest_commit_error:
            raise self.latest_commit_error
        return self.latest_commit_sha

    def close_pull_request(self, slug: str, number: int) -> None:
        if "close" in self.write_failures:
            raise self.write_failures["close"]
        self.closed.append(number)

    def add_label(self, slug: str, number: int, label: str) -> None:
        if self.label_error:
            raise self.label_error
        self.added_labels.append((number, label))

    def remove_label(self, slug: str, number: int, label: str) -> None:
        if self.label_error:
            raise self.label_error
        self.removed_labels.append((number, label))

    def create_pull_request(self, slug: str, **fields: object) -> PullRequest:
        self.created.append({"slug": slug, **fields})
        # The first pull request is #7, as PULL_REQUEST_URL says; later ones count up.
        number = 6 + len(self.created)
        self.pull_request = PullRequest(
            number,
            PULL_REQUEST_URL.replace("/7", f"/{number}"),
            draft=bool(fields["draft"]),
            external_id=f"PR_{number}",
            title=str(fields["title"]),
            branch=str(fields["branch"]),
        )
        return self.pull_request

    def set_draft(self, slug: str, pull_request: PullRequest, draft: bool) -> None:
        assert pull_request.external_id == "PR_7"
        self.drafts.append(draft)
        assert self.pull_request is not None
        self.pull_request = replace(self.pull_request, draft=draft)
        # GitHub can apply a mutation and still answer with an error.
        if "draft" in self.write_failures:
            raise self.write_failures["draft"]

    def read_pull_request(self, slug: str, number: int) -> PullRequest:
        found = [item for item in self.open_pull_requests if item.number == number]
        if not found:
            raise GitError(f"gh failed: HTTP 404: pull request {number}")
        return found[0]

    def pull_request_state(self, slug: str, number: int) -> PullRequestState:
        self.state_lookups.append((slug, number))
        if number in self.state_errors:
            raise self.state_errors[number]
        return cast(PullRequestState, self.pull_request_states.get(number, "open"))

    def pull_request_times(self, slug: str, number: int) -> PullRequestTimes:
        if number in self.state_errors:
            raise self.state_errors[number]
        state = self.pull_request_states.get(number, "open")
        ended = None if state == "open" else self.pull_request_ended_at
        return PullRequestTimes(
            cast(PullRequestState, state), self.pull_request_opened_at, ended
        )

    def pull_request_files(self, slug: str, number: int) -> tuple[PullRequestFile, ...]:
        self.file_lookups.append((slug, number))
        if self.file_error:
            raise self.file_error
        return self.pull_request_file_list

    def pull_request_comments(self, slug: str, number: int) -> tuple[Comment, ...]:
        return (*self.comments, *self.on_pull_request)

    def reviews(self, slug: str, number: int) -> tuple[Comment, ...]:
        return tuple(self.review_summaries)

    def merge_pull_request(
        self, slug: str, number: int, title: str, head_commit: str
    ) -> None:
        # Every attempt is recorded, so a test sees a refused merge not retried.
        self.merges.append((number, title, head_commit))
        if self.merge_error:
            raise self.merge_error
        self.pull_request_states[number] = "merged"

    def has_merge_queue(self, slug: str, branch: str) -> bool:
        if self.queue_lookup_error:
            raise self.queue_lookup_error
        return branch in self.queue_branches

    def enqueue_pull_request(self, slug: str, pull_request: PullRequest) -> None:
        self.queued.append((pull_request.number, pull_request.head_commit))
        if self.enqueue_error:
            raise self.enqueue_error

    def merge_queue_state(self, slug: str, number: int) -> MergeQueueState:
        self.queue_state_lookups.append(number)
        if self.queue_state_error:
            raise self.queue_state_error
        return self.queue_state

    def add_comment(self, slug: str, number: int, body: str) -> int:
        if "comment" in self.write_failures:
            raise self.write_failures["comment"]
        self.replies.append((number, body))
        comment_id = 9000 + len(self.posted)
        self.posted[comment_id] = (number, body)
        self.comments_on_number.setdefault(number, []).append(
            Comment(comment_id, "conversation", "wonka[bot]", "NONE", body, "")
        )
        return comment_id

    def add_reaction(self, slug: str, comment: Comment, content: str = "+1") -> None:
        if "reaction" in self.write_failures:
            raise self.write_failures["reaction"]
        self.reactions.append((comment.kind, comment.id, content))

    def edit_comment(self, slug: str, comment_id: int, body: str) -> None:
        if "edit" in self.write_failures:
            raise self.write_failures["edit"]
        assert comment_id in self.posted
        self.edits.append((comment_id, body))

    def comment_updated_at(self, slug: str, comment_id: int) -> str:
        if "comment_time" in self.write_failures:
            raise self.write_failures["comment_time"]
        assert comment_id in self.posted
        return self.now

    def pull_request_body(self, slug: str, number: int) -> str:
        return self.bodies.get(number, str(self.created[number - 7]["body"]))

    def edit_pull_request_body(self, slug: str, number: int, body: str) -> None:
        if "body" in self.write_failures:
            raise self.write_failures["body"]
        self.bodies[number] = body

    def status(self) -> str:
        """The latest text of Wonka's status comment."""
        (comment_id,) = [
            identifier
            for identifier, (_, body) in self.posted.items()
            if "<!-- wonka:status -->" in body
        ]
        edits = [body for identifier, body in self.edits if identifier == comment_id]
        return edits[-1] if edits else self.posted[comment_id][1]

    def reply_in_thread(
        self, slug: str, number: int, comment_id: int, body: str
    ) -> None:
        if "thread_reply" in self.write_failures:
            raise self.write_failures["thread_reply"]
        self.thread_replies.append((number, comment_id, body))

    def review_threads(self, slug: str, number: int) -> tuple[ReviewThread, ...]:
        if "threads" in self.write_failures:
            raise self.write_failures["threads"]
        return tuple(self.threads)

    def resolve_thread(self, slug: str, thread: ReviewThread) -> None:
        if "resolve" in self.write_failures:
            raise self.write_failures["resolve"]
        self.resolved.append(thread.id)

    def checks(self, slug: str, commit: str) -> tuple[Check, ...]:
        self.checked_commits.append(commit)
        if self.checks_error:
            raise self.checks_error
        if "checks" in self.read_failures:
            raise self.read_failures["checks"]
        runs = self.checks_by_commit.get(commit, self.check_runs)
        statuses = self.statuses_by_commit.get(commit, self.check_statuses)
        return (*runs, *statuses)

    def required_checks(self, slug: str, branch: str) -> tuple[RequiredCheck, ...]:
        self.required_lookups.append(branch)
        if "required_checks" in self.read_failures:
            raise self.read_failures["required_checks"]
        return tuple(self.required)

    def why_never_started(self, slug: str, check: Check) -> str | None:
        reason = self.never_started.get(check.id)
        if isinstance(reason, GitError):
            raise reason
        return reason

    def check_log(self, slug: str, check: Check) -> str:
        self.requested_logs.append(check.id)
        if check.id not in self.logs:
            raise GitError("gh failed: HTTP 404: Not Found")
        return self.logs[check.id]

    def checks_ran_on(self, commit: str) -> None:
        """Say which commit the pull request's checks ran on."""
        assert self.pull_request is not None
        self.pull_request = replace(self.pull_request, head_commit=commit)


# The tests that predate the forge interface spell the fake's name the old way.
FakeGitHub = FakeForge


def notices(github: FakeForge) -> list[str]:
    """Return the comments Wonka posted that are not its status comment."""
    return [
        body
        for _, body in github.posted.values()
        if "<!-- wonka:status -->" not in body
    ]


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


def api_comment(identifier: int, body: str, **extra: object) -> dict[str, Any]:
    return {
        "id": identifier,
        "user": {"login": "maintainer"},
        "author_association": "OWNER",
        "body": body,
        "updated_at": "2026-10-14T10:00:00Z",
        **extra,
    }
