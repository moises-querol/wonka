"""The interface of the code host Wonka acts on, and the forge it builds.

`Forge` declares every operation Wonka runs against an issue, comment, label,
pull request, review, check, repository content, and the current user. A host
implements it: `GitHub` is the only implementation today. Everything outside
`wonka.git` receives a `Forge` from `wonka.settings.forge()`, so no command
names a host.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Protocol, runtime_checkable

from wonka.git.account import Account, GitHubApp, UserAccount
from wonka.git.github import GitHub
from wonka.git.host import Host
from wonka.git.records import (
    Check,
    Comment,
    Issue,
    IssueReference,
    LabelledIssue,
    MergeQueueState,
    PullRequest,
    PullRequestFile,
    PullRequestState,
    PullRequestTimes,
    Pusher,
    RequiredCheck,
    ReviewThread,
    Terms,
)
from wonka.git.repository import Identity


@runtime_checkable
class Forge(Protocol):
    """The operations Wonka runs on the code host it acts on.

    A forge owns its vocabulary (`terms`), its webhook headers, and the
    verification of a delivery's signature, so no caller names them.
    """

    host: Host
    terms: Terms
    # The headers a webhook delivery carries the event's name, the signature,
    # and the delivery's id in.
    event_header: str
    signature_header: str
    delivery_header: str

    @property
    def account(self) -> Account:
        """Return who Wonka acts as on the host."""
        ...

    def signed(self, secret: str, body: bytes, signature: str) -> bool:
        """Whether a delivery's signature is the body's HMAC under the secret."""
        ...

    def webhook_branch(self, payload: dict[str, Any]) -> str:
        """Return the head branch of the pull request a delivery payload names."""
        ...

    def current_user(self) -> str:
        """Return the account the forge's credentials authenticate."""
        ...

    def issue_details(self, reference: IssueReference) -> Issue:
        """Read an issue without its comments."""
        ...

    def issue_comments(self, reference: IssueReference) -> tuple[Comment, ...]:
        """Read an issue's conversation comments."""
        ...

    def issue(self, reference: IssueReference) -> Issue:
        """Read an issue with all of its comments."""
        ...

    def pull_requests(self, slug: str) -> tuple[PullRequest, ...]:
        """List a repository's open pull requests."""
        ...

    def pull_requests_for_commit(self, slug: str, sha: str) -> tuple[PullRequest, ...]:
        """Return the pull requests the host associates with a commit."""
        ...

    def contents(self, slug: str, path: str, branch: str) -> bytes:
        """Read one file from a branch."""
        ...

    def languages(self, slug: str) -> dict[str, int]:
        """Return the bytes of code the host counts in each language."""
        ...

    def tree(self, slug: str, branch: str) -> tuple[str, ...]:
        """Return the path of every file on a branch."""
        ...

    def root_entries(self, slug: str, branch: str) -> dict[str, tuple[str, str, int]]:
        """Return the mode, git hash, and size of each entry at a branch's root."""
        ...

    def blob(self, slug: str, sha: str) -> bytes:
        """Read one file's content by its git hash."""
        ...

    def latest_commit(self, slug: str, branch: str) -> str:
        """Return the commit at the head of a branch."""
        ...

    def labelled_issues(
        self, slug: str, label: str, state: str = "open"
    ) -> tuple[LabelledIssue, ...]:
        """Return the issues that carry a label, oldest first."""
        ...

    def organisation_issues(
        self, organisation: str, label: str
    ) -> tuple[LabelledIssue, ...]:
        """Search an owner's repositories for open issues carrying a label."""
        ...

    def open_blocking_issues(
        self, reference: IssueReference
    ) -> tuple[IssueReference, ...]:
        """Return an issue's blocking issues that are still open."""
        ...

    def blocked_by(self, reference: IssueReference) -> tuple[LabelledIssue, ...]:
        """Return every issue that blocks an issue, open or closed."""
        ...

    def sub_issues(self, parent: IssueReference) -> tuple[LabelledIssue, ...]:
        """Return an issue's sub-issues, open or closed, in the host's order."""
        ...

    def issue_id(self, reference: IssueReference) -> int:
        """Return an issue's id, which links between issues name."""
        ...

    def add_sub_issue(self, parent: IssueReference, sub_issue_id: int) -> None:
        """Make the issue with id `sub_issue_id` a sub-issue of `parent`."""
        ...

    def add_blocked_by(self, reference: IssueReference, blocker_id: int) -> None:
        """Mark an issue as blocked by the issue with id `blocker_id`."""
        ...

    def repository_access(self, slug: str) -> tuple[bool, frozenset[str]]:
        """Return whether a repository takes issues, and the roles it grants."""
        ...

    def create_issue(self, slug: str, title: str, body: str) -> IssueReference:
        """Open an issue and return its reference."""
        ...

    def close_issue(self, slug: str, number: int) -> None:
        """Close an issue without deleting it."""
        ...

    def add_comment(self, slug: str, number: int, body: str) -> int:
        """Comment on an issue or pull request; return the comment's id."""
        ...

    def edit_comment(self, slug: str, comment_id: int, body: str) -> None:
        """Replace the text of a conversation comment."""
        ...

    def comment_updated_at(self, slug: str, comment_id: int) -> str:
        """Return when a conversation comment last changed, by the host's clock."""
        ...

    def add_reaction(self, slug: str, comment: Comment, content: str = "+1") -> None:
        """React to a comment; a review summary takes no reaction."""
        ...

    def add_label(self, slug: str, number: int, label: str) -> None:
        """Put a label on an issue."""
        ...

    def remove_label(self, slug: str, number: int, label: str) -> None:
        """Take a label off an issue."""
        ...

    def reply_in_thread(
        self, slug: str, number: int, comment_id: int, body: str
    ) -> None:
        """Reply in the thread of a comment on a file of a pull request."""
        ...

    def review_threads(self, slug: str, number: int) -> tuple[ReviewThread, ...]:
        """Read a pull request's threads of comments on files."""
        ...

    def resolve_thread(self, slug: str, thread: ReviewThread) -> None:
        """Mark a thread of comments on a file as resolved."""
        ...

    def find_pull_request(self, slug: str, branch: str) -> PullRequest | None:
        """Return the open pull request for a branch of the repository, if any."""
        ...

    def read_pull_request(self, slug: str, number: int) -> PullRequest:
        """Read one pull request, open or not."""
        ...

    def pull_request_state(self, slug: str, number: int) -> PullRequestState:
        """Return whether a pull request is open, closed, or merged."""
        ...

    def pull_request_times(self, slug: str, number: int) -> PullRequestTimes:
        """Return how a pull request stands, and when it opened and ended."""
        ...

    def pull_request_files(self, slug: str, number: int) -> tuple[PullRequestFile, ...]:
        """Read every file the pull request changed, with its line counts."""
        ...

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
        ...

    def pull_request_body(self, slug: str, number: int) -> str:
        """Return a pull request's description, empty when it has none."""
        ...

    def edit_pull_request_body(self, slug: str, number: int, body: str) -> None:
        """Replace a pull request's description."""
        ...

    def close_pull_request(self, slug: str, number: int) -> None:
        """Close a pull request without merging it."""
        ...

    def set_draft(self, slug: str, pull_request: PullRequest, draft: bool) -> None:
        """Turn a pull request into a draft, or mark it ready for review."""
        ...

    def pull_request_comments(self, slug: str, number: int) -> tuple[Comment, ...]:
        """Read conversation comments, file comments, and review summaries."""
        ...

    def reviews(self, slug: str, number: int) -> tuple[Comment, ...]:
        """Read every review summary of a pull request, each with its state."""
        ...

    def checks(self, slug: str, commit: str) -> tuple[Check, ...]:
        """Read every check on a commit: its runs and its latest statuses."""
        ...

    def why_never_started(self, slug: str, check: Check) -> str | None:
        """Say why the host never started a failed job; None if it started."""
        ...

    def check_log(self, slug: str, check: Check) -> str:
        """Return the part of a job's log that shows its error."""
        ...

    def merge_pull_request(
        self, slug: str, number: int, title: str, head_commit: str
    ) -> None:
        """Squash-merge a pull request, titling its commit like the pull request."""
        ...

    def has_merge_queue(self, slug: str, branch: str) -> bool:
        """Whether a branch requires its pull requests to merge through a queue."""
        ...

    def enqueue_pull_request(self, slug: str, pull_request: PullRequest) -> None:
        """Add a pull request to its base branch's merge queue."""
        ...

    def merge_queue_state(self, slug: str, number: int) -> MergeQueueState:
        """Read whether a pull request waits in the merge queue, or why it left."""
        ...

    def pusher(self, slug: str, branch: str, commit: str) -> Pusher | None:
        """Who pushed `commit` as the head of `branch`."""
        ...

    def association(self, slug: str, login: str) -> str:
        """The role an account holds in a repository."""
        ...

    def required_checks(self, slug: str, branch: str) -> tuple[RequiredCheck, ...]:
        """Read the status checks a branch requires, without repeats."""
        ...


def account(
    identity: Identity,
    host: Host,
    *,
    app_id: str | None,
    key_file: Path | None,
) -> Account:
    """Return who Wonka acts as on the host: its App when `app_id` and
    `key_file` name one, else the user that `identity` signs as."""
    if app_id is None or key_file is None:
        return UserAccount(identity, host)
    return GitHubApp(app_id, key_file, host=host)


def build(account: Account) -> Forge:
    """Return the forge Wonka acts on, as `account` acts on it."""
    return GitHub(account)
