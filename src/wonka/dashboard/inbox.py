"""The inbox: every stored issue that waits for a person, oldest first.

An issue waits while its log records `waiting`, which `work` sets in a
situation that asks for a person and clears once the issue goes on. Merged
and closed issues never wait, whatever the page's scope. One read of the
store finds the waiting issues with every field an entry shows, from its
columns, so no log is read whole. Like the rest of the API it only reads the
store, and an issue whose log is missing or unreadable is left out, so it
stops none of the others.
"""

from __future__ import annotations

from datetime import UTC, datetime

from pydantic import BaseModel

from wonka.dashboard.api import restart
from wonka.git import GITHUB_COM, GitHubHost, IssueReference
from wonka.store import SchemaChangedError, Store, WaitingIssue
from wonka.workspace.log import UNREADABLE, unread_version


class InboxEntry(BaseModel):
    """One waiting issue, and `url`, where the person answers it.

    `url` is the pull request's when the log records one, else the issue's.
    `phase` says why it waits and `next_step` what the person can do.
    """

    slug: str
    number: int
    title: str | None
    issue_url: str
    url: str
    situation: str
    phase: str
    next_step: str
    since: str


class Inbox(BaseModel):
    """The waiting issues of every repository, or the error that stops it."""

    entries: list[InboxEntry]
    error: str | None = None


def inbox(store: Store, host: GitHubHost = GITHUB_COM) -> Inbox:
    """Every waiting issue of the store, the one that has waited longest first."""
    if not store.exists():
        return Inbox(entries=[])
    entries: list[tuple[datetime, InboxEntry]] = []
    try:
        for issue in store.waiting_issues():
            try:
                entry = _entry(issue, host)
                if entry is not None:
                    entries.append((_moment(entry.since), entry))
            except UNREADABLE:
                continue
    except SchemaChangedError as error:
        return Inbox(entries=[], error=restart(error))
    entries.sort(key=lambda item: item[0])
    return Inbox(entries=[entry for _, entry in entries])


def _moment(time: str) -> datetime:
    """A recorded time, comparable with any other; one without a zone is UTC."""
    moment = datetime.fromisoformat(time)
    return moment if moment.tzinfo else moment.replace(tzinfo=UTC)


def _entry(issue: WaitingIssue, host: GitHubHost) -> InboxEntry | None:
    """The issue's entry, unless its log is of a version this Wonka cannot
    read or its `waiting` lacks a field the entry shows."""
    if unread_version({"version": issue.log_version}) is not None:
        return None
    if issue.phase is None or issue.next_step is None or issue.since is None:
        return None
    issue_url = (
        issue.issue_url or IssueReference.from_slug(issue.slug, issue.number, host).url
    )
    return InboxEntry(
        slug=issue.slug,
        number=issue.number,
        title=issue.title,
        issue_url=issue_url,
        url=issue.pull_request_url or issue_url,
        situation=issue.situation,
        phase=issue.phase,
        next_step=issue.next_step,
        since=issue.since,
    )
