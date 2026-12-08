"""The inbox: every stored issue that waits for a person, oldest first.

An issue waits while its log records `waiting`, which `work` sets in a
situation that asks for a person and clears once the issue goes on. Merged
and closed issues never wait, whatever the page's scope. The store's
summaries find the waiting issues, so only their logs are read, for what
each entry shows. Like the rest of the API it only reads the store, and an
issue whose log is missing or unreadable is left out, so it stops none of
the others.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any

from pydantic import BaseModel

from wonka.dashboard.api import restart
from wonka.dashboard.groups import WAITING
from wonka.git import GITHUB_COM, GitHubHost, IssueReference
from wonka.store import SchemaChangedError, Store
from wonka.workspace.log import FINISHED, UNREADABLE, unread_version

# How many waiting issues the inbox reads at a time.
PAGE = 200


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
        cursor: str | None = None
        while True:
            page = store.summaries(WAITING, "number", cursor=cursor, limit=PAGE)
            for summary in page.summaries:
                issue = IssueReference.from_slug(summary.slug, summary.number, host)
                try:
                    entry = _entry(issue, store.log(issue))
                    if entry is not None:
                        entries.append((_moment(entry.since), entry))
                except UNREADABLE:
                    continue
            if (cursor := page.cursor) is None:
                break
    except SchemaChangedError as error:
        return Inbox(entries=[], error=restart(error))
    entries.sort(key=lambda item: item[0])
    return Inbox(entries=[entry for _, entry in entries])


def _moment(time: str) -> datetime:
    """A recorded time, comparable with any other; one without a zone is UTC."""
    moment = datetime.fromisoformat(time)
    return moment if moment.tzinfo else moment.replace(tzinfo=UTC)


def _entry(issue: IssueReference, log: Mapping[str, Any] | None) -> InboxEntry | None:
    """The issue's entry while its log says it waits; raises on a bad log."""
    if log is None or unread_version(log) is not None:
        return None
    waiting = log.get("waiting")
    if waiting is None or log.get("status") in FINISHED:
        return None
    details = log.get("issue") or {}
    issue_url = details.get("url") or issue.url
    pull_request = log.get("pull_request")
    return InboxEntry(
        slug=issue.slug,
        number=issue.number,
        title=details.get("title"),
        issue_url=issue_url,
        url=pull_request["url"] if pull_request else issue_url,
        situation=waiting["situation"],
        phase=waiting["phase"],
        next_step=waiting["next_step"],
        since=waiting["since"],
    )
