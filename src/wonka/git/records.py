"""Repository and issue references, and the records read from the forge."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Literal

from wonka.git.host import DEFAULT_HOST, Host

# The repository roles that may be trusted; anyone has a wider role, such as
# CONTRIBUTOR, on a public repository.
ASSOCIATIONS = ("OWNER", "MEMBER", "COLLABORATOR")
_FAILED_CONCLUSIONS = {"failure", "timed_out"}
# Conclusions that leave nothing to fix.
_PASSED_CONCLUSIONS = {"success", "neutral", "skipped"}
# The status of a required check that has not reported on a commit, as the
# host shows it on a pull request.
EXPECTED_STATUS = "expected"
_SLUG = re.compile(r"(?P<owner>[\w.-]+)/(?P<repository>[\w.-]+)")
# The short forms a person may type instead of a URL on the configured host.
_SHORT_ISSUE = re.compile(_SLUG.pattern + r"[#/](?P<number>\d+)")
REPOSITORY_FORM = "<owner>/<repository>"
ISSUE_FORM = f"{REPOSITORY_FORM}#<number>"
# Names that would lead a path out of its folder, which no repository has.
_DOTS = {".", ".."}
PullRequestState = Literal["merged", "closed", "open"]


@dataclass(frozen=True)
class Terms:
    """The forge's words for itself and its objects, for prompts.

    A forge that calls a pull request a merge request, as Gitea does, fills
    `{pull_request}` in Wonka's prompts with its own word.
    """

    host: str = "the code host"
    pull_request: str = "pull request"


def is_slug(text: str) -> bool:
    """Whether text names a repository as `<owner>/<repository>`."""
    match = _SLUG.fullmatch(text)
    return match is not None and not {match["owner"], match["repository"]} & _DOTS


def repository_url_form(host: Host) -> str:
    """The URL form of a repository on `host`, for messages."""
    return f"{host.web_url}/{REPOSITORY_FORM}"


def issue_url_form(host: Host) -> str:
    """The URL form of an issue on `host`, for messages."""
    return f"{repository_url_form(host)}/issues/<number>"


def _issue_url(text: str, host: Host) -> re.Match[str] | None:
    """Match an issue's full URL on `host`, unless it names a dot folder."""
    match = re.fullmatch(
        re.escape(host.web_url)
        + "/"
        + _SLUG.pattern
        + r"/issues/(?P<number>\d+)(?:[/?#].*)?",
        text.strip(),
    )
    if not match or {match["owner"], match["repository"]} & _DOTS:
        return None
    return match


@dataclass(frozen=True)
class RepositoryReference:
    """A repository on the configured host, accepted with or without .git."""

    owner: str
    repository: str
    host: Host = DEFAULT_HOST

    @classmethod
    def read(cls, text: str, host: Host) -> RepositoryReference:
        """Read a repository a person typed: `<owner>/<repository>`, or its URL
        on `host`, with or without .git."""
        value = text.strip()
        match = _SLUG.fullmatch(value) or re.fullmatch(
            re.escape(host.web_url)
            + r"/(?P<owner>[\w.-]+)/(?P<repository>[\w.-]+?)(?:\.git)?/?",
            value,
        )
        if not match or {match["owner"], match["repository"]} & _DOTS:
            raise ValueError(
                f"Not a repository on {host.web_url}: {text}. Expected "
                f"{REPOSITORY_FORM} or {repository_url_form(host)}."
            )
        return cls(match["owner"], match["repository"], host)

    @classmethod
    def from_slug(cls, slug: str, host: Host = DEFAULT_HOST) -> RepositoryReference:
        """Name a repository given as `<owner>/<repository>`."""
        if not is_slug(slug):
            raise ValueError(f"Not a repository: {slug}. Expected {REPOSITORY_FORM}.")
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
    """The repository and number an issue URL on the host points to."""

    owner: str
    repository: str
    number: int
    host: Host = DEFAULT_HOST

    @classmethod
    def from_slug(cls, slug: str, number: int, host: Host) -> IssueReference:
        """Name issue `number` of a repository given as `<owner>/<repository>`."""
        owner, repository = slug.split("/")
        return cls(owner, repository, number, host)

    @classmethod
    def parse(cls, url: str, host: Host = DEFAULT_HOST) -> IssueReference:
        """Read an issue's full URL on `host`, as the host and Wonka's logs give it."""
        match = _issue_url(url, host)
        if not match:
            raise ValueError(
                f"Not an issue URL on {host.hostname}: {url}. Expected "
                f"{issue_url_form(host)}."
            )
        return cls(match["owner"], match["repository"], int(match["number"]), host)

    @classmethod
    def read(cls, text: str, host: Host) -> IssueReference:
        """Read an issue a person typed: `<owner>/<repository>#<number>`,
        `<owner>/<repository>/<number>`, or its full URL on `host`."""
        value = text.strip()
        match = _SHORT_ISSUE.fullmatch(value) or _issue_url(value, host)
        if not match or {match["owner"], match["repository"]} & _DOTS:
            raise ValueError(
                f"Not an issue on {host.web_url}: {text}. Expected "
                f"{ISSUE_FORM} or {issue_url_form(host)}."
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
    """An issue from a listing: its blocker count, body, state, comments, and
    labels."""

    reference: IssueReference
    total_blocked_by: int = 0
    created_at: str = ""
    title: str = ""
    body: str = ""
    open: bool = True
    comments: int = 0
    labels: tuple[str, ...] = ()


@dataclass(frozen=True)
class Comment:
    """A comment on an issue or pull request.

    `kind` is `conversation`, `review_comment` (attached to a file), or
    `review`. Identifiers are unique only within one kind. `in_reply_to` is
    the first comment of the thread a reply on a file belongs to. `state` is
    the review summary's `CHANGES_REQUESTED`, `APPROVED`, `COMMENTED`, or
    `DISMISSED`, and empty for the other kinds. `quoted` holds comments by
    others that Wonka read this one with, such as the CodeRabbit fix prompt
    of a scenario it links; they are never the author's own words.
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
    quoted: tuple[Comment, ...] = ()
    created_at: str = ""


@dataclass(frozen=True)
class Trust:
    """Whose comments are read: repository roles, and logins whatever their role.

    `logins` are in lower case, since logins ignore case on the host.
    """

    associations: frozenset[str] = frozenset(ASSOCIATIONS)
    logins: frozenset[str] = frozenset()

    def trusts(self, comment: Comment) -> bool:
        return self.trusts_account(comment.author, comment.association)

    def trusts_account(self, login: str, association: str) -> bool:
        """Whether an account with this repository role is trusted."""
        return association in self.associations or login.lower() in self.logins


@dataclass(frozen=True)
class Pusher:
    """Who pushed a commit to a branch; `bot` says it was not a person."""

    login: str
    bot: bool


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
    """An issue; `created_at` is when it was opened, as the host's ISO 8601 time.

    `author` opened it and `association` is their role in the repository, as
    the host names an `author_association`.
    """

    reference: IssueReference
    title: str
    body: str
    comments: tuple[Comment, ...]
    labels: tuple[str, ...] = ()
    open: bool = True
    created_at: str = ""
    author: str = ""
    association: str = ""


@dataclass(frozen=True)
class PullRequestTimes:
    """How a pull request stands, and when it opened and merged or closed.

    Times are the host's ISO 8601 ones; `ended_at` is None while it is open.
    """

    state: PullRequestState
    opened_at: str
    ended_at: str | None


@dataclass(frozen=True)
class PullRequest:
    """An open pull request; `head_commit` is the commit its checks ran on.

    `external_id` is its id on the host, which changing its draft state needs,
    and `branch` the name of its head branch. `mergeable` says whether it
    merges without conflict, None while the host has not worked it out.
    """

    number: int
    url: str
    head_commit: str = ""
    draft: bool = False
    external_id: str = ""
    title: str = ""
    branch: str = ""
    mergeable: bool | None = None


@dataclass(frozen=True)
class Check:
    """The latest run of one check on a commit, such as a CI job.

    `status` is `queued`, `in_progress`, or `completed`, or `expected` for a
    required check that has not reported; `conclusion` is set once it
    completed. `has_log` says whether the host's own CI ran it, which is what
    makes its log readable. `integration_id` is the integration that ran a
    check run, None for a commit status, whose `integration_status` says
    whether some integration posted it: the host does not say which.
    """

    id: int
    name: str
    status: str
    conclusion: str | None
    summary: str = ""
    has_log: bool = False
    log: str = ""
    details_url: str = ""
    integration_id: int | None = None
    integration_status: bool = False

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
class RequiredCheck:
    """A status check a branch requires before a pull request merges into it.

    `required_integration_id`, when set, is the one integration that meets it,
    with a check run or a commit status; without it, any check run or commit
    status of that name does. A status any integration posted counts as that
    integration's, since the host does not say which it was, and the host
    itself still checks it before a merge.
    """

    name: str
    required_integration_id: int | None = None

    def met_by(self, check: Check) -> bool:
        return check.name == self.name and (
            self.required_integration_id is None
            or check.integration_id == self.required_integration_id
            or check.integration_status
        )


@dataclass(frozen=True)
class PullRequestFile:
    """One file a pull request changed, with its line counts from the host.

    `status` is `added`, `modified`, `removed`, `renamed`, `copied`,
    `changed`, or `unchanged`.
    """

    path: str
    status: str
    additions: int
    deletions: int


@dataclass(frozen=True)
class QueueRemoval:
    """The host's merge queue taking a pull request out without merging it.

    `reason` is the host's own word for why, such as `merge_conflict`,
    `failed_checks`, or `manual`; `by_person` says a person removed it.
    """

    reason: str
    by_person: bool


@dataclass(frozen=True)
class MergeQueueState:
    """Where a pull request stands with its base branch's merge queue.

    `removal` is the queue's latest removal of it, when that came after it
    last joined, and None while it waits in the queue or never left it.
    """

    queued: bool
    draft: bool
    removal: QueueRemoval | None
