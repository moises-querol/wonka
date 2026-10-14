"""GitHub issues, comments, and pull requests through the GitHub CLI."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass

from wonka.git.process import run

_ISSUE_URL = re.compile(
    r"https://github\.com/(?P<owner>[\w.-]+)/(?P<repository>[\w.-]+)"
    r"/issues/(?P<number>\d+)(?:[/?#].*)?"
)
# Comments from anyone else may be written by strangers on a public repository.
_TRUSTED_ASSOCIATIONS = {"OWNER", "MEMBER", "COLLABORATOR"}


@dataclass(frozen=True)
class IssueReference:
    """The repository and number a GitHub issue URL points to."""

    owner: str
    repository: str
    number: int

    @classmethod
    def parse(cls, url: str) -> IssueReference:
        match = _ISSUE_URL.fullmatch(url.strip())
        if not match or {match["owner"], match["repository"]} & {".", ".."}:
            raise ValueError(
                f"Not a GitHub issue URL: {url}. "
                "Expected https://github.com/<owner>/<repository>/issues/<number>."
            )
        return cls(match["owner"], match["repository"], int(match["number"]))

    @property
    def slug(self) -> str:
        return f"{self.owner}/{self.repository}"

    @property
    def url(self) -> str:
        return f"https://github.com/{self.slug}/issues/{self.number}"

    @property
    def clone_url(self) -> str:
        return f"https://github.com/{self.slug}.git"


@dataclass(frozen=True)
class Comment:
    """A comment on an issue or pull request.

    `kind` is `conversation`, `review_comment` (attached to a file), or
    `review`. Identifiers are unique only within one kind.
    """

    id: int
    kind: str
    author: str
    association: str
    body: str
    updated_at: str
    path: str | None = None
    line: int | None = None

    @property
    def trusted(self) -> bool:
        """Whether the author has a role in the repository."""
        return self.association in _TRUSTED_ASSOCIATIONS


@dataclass(frozen=True)
class Issue:
    reference: IssueReference
    title: str
    body: str
    comments: tuple[Comment, ...]


@dataclass(frozen=True)
class PullRequest:
    number: int
    url: str
    draft: bool


def _comment(payload: dict[str, object], kind: str) -> Comment:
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
    )


def _pull_request(payload: dict[str, object]) -> PullRequest:
    return PullRequest(
        number=int(payload["number"]),
        url=str(payload["html_url"]),
        draft=bool(payload.get("draft")),
    )


def _pages(text: str) -> list[dict[str, object]]:
    """Join the JSON arrays `gh api --paginate` prints one after another."""
    decoder = json.JSONDecoder()
    items: list[dict[str, object]] = []
    position = 0
    while position < len(text):
        if text[position].isspace():
            position += 1
            continue
        page, position = decoder.raw_decode(text, position)
        items.extend(page)
    return items


class GitHub:
    """Read and write GitHub issues and pull requests with `gh`.

    `gh` authenticates with `GH_TOKEN` or its own stored login.
    """

    def __init__(self, timeout: int = 60) -> None:
        self.timeout = timeout

    def issue(self, reference: IssueReference) -> Issue:
        """Read an issue with all of its comments."""
        path = f"repos/{reference.slug}/issues/{reference.number}"
        payload = json.loads(self._api(path))
        return Issue(
            reference=reference,
            title=str(payload["title"]),
            body=str(payload.get("body") or ""),
            comments=self._comments(f"{path}/comments", "conversation"),
        )

    def add_comment(self, slug: str, number: int, body: str) -> Comment:
        """Add a conversation comment to an issue or pull request."""
        payload = json.loads(
            self._api(
                "--method",
                "POST",
                f"repos/{slug}/issues/{number}/comments",
                "--raw-field",
                f"body={body}",
            )
        )
        return _comment(payload, "conversation")

    def find_pull_request(self, slug: str, branch: str) -> PullRequest | None:
        """Return the open pull request for a branch of the repository, if any."""
        owner = slug.split("/", 1)[0]
        found = _pages(
            self._api(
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
        """Open a pull request from a pushed branch."""
        payload = json.loads(
            self._api(
                "--method",
                "POST",
                f"repos/{slug}/pulls",
                "--raw-field",
                f"title={title}",
                "--raw-field",
                f"head={branch}",
                "--raw-field",
                f"base={base}",
                "--raw-field",
                f"body={body}",
                "--field",
                f"draft={str(draft).lower()}",
            )
        )
        return _pull_request(payload)

    def pull_request_comments(self, slug: str, number: int) -> tuple[Comment, ...]:
        """Read conversation comments, file comments, and review summaries."""
        comments = (
            *self._comments(f"repos/{slug}/issues/{number}/comments", "conversation"),
            *self._comments(f"repos/{slug}/pulls/{number}/comments", "review_comment"),
            *self._comments(f"repos/{slug}/pulls/{number}/reviews", "review"),
        )
        return tuple(comment for comment in comments if comment.body.strip())

    def _comments(self, path: str, kind: str) -> tuple[Comment, ...]:
        payloads = _pages(self._api("--paginate", f"{path}?per_page=100"))
        return tuple(_comment(payload, kind) for payload in payloads)

    def _api(self, *arguments: str) -> str:
        return run(
            [
                "gh",
                "api",
                "--header",
                "Accept: application/vnd.github+json",
                *arguments,
            ],
            timeout=self.timeout,
        )
