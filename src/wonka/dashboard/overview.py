"""The overview the dashboard opens on: counts across every repository.

It reads no log: its counts come from one grouped query, and its oldest
failed and stale issues from the store's summaries.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from pydantic import BaseModel

from wonka.dashboard.api import RepositoryState, repository_state, restart
from wonka.dashboard.groups import STALE_AFTER, Counts, filters
from wonka.dashboard.lists import scope_counts
from wonka.git import GITHUB_COM, GitHubHost, IssueReference
from wonka.store import (
    IssueSummary,
    PullRequestCondition,
    SchemaChangedError,
    Store,
)

# How many of the oldest failed and stale issues the overview names.
OLDEST = 5


class SummaryRow(BaseModel):
    """One issue as the store's columns hold it, with its link."""

    slug: str
    number: int
    url: str
    title: str | None
    status: str | None
    pull_request: int | None
    pull_request_condition: PullRequestCondition | None = None
    updated_at: str


class RepositoryRow(BaseModel):
    """One repository's counts, state, and last save."""

    slug: str
    state: RepositoryState
    counts: Counts
    updated_at: str | None


class Overview(BaseModel):
    """Counts across every repository, per repository, and the oldest issues
    that failed or went stale; `stale_after` is in seconds."""

    counts: Counts
    repositories: list[RepositoryRow]
    oldest_failed: list[SummaryRow]
    oldest_stale: list[SummaryRow]
    stale_after: int
    as_of: str
    error: str | None = None


def overview(
    store: Store,
    host: GitHubHost = GITHUB_COM,
    stale_after: timedelta = STALE_AFTER,
    now: datetime | None = None,
) -> Overview:
    """The overview of the store at `now`, by default the present."""
    now = now or datetime.now(UTC)
    answer = Overview(
        counts=Counts(),
        repositories=[],
        oldest_failed=[],
        oldest_stale=[],
        stale_after=int(stale_after.total_seconds()),
        as_of=now.isoformat(timespec="seconds"),
    )
    if not store.exists():
        return answer
    groups = filters(now, stale_after)
    try:
        for slug, updated_at, counts in scope_counts(store, now, stale_after, None):
            answer.counts = answer.counts.add(counts)
            answer.repositories.append(
                RepositoryRow(
                    slug=slug,
                    state=repository_state(counts),
                    counts=counts,
                    updated_at=updated_at,
                )
            )
        answer.oldest_failed, answer.oldest_stale = (
            [
                _row(summary, host)
                for summary in store.summaries(
                    groups[name], "updated", descending=False, limit=OLDEST
                ).summaries
            ]
            for name in ("failed", "stale")
        )
    except SchemaChangedError as error:
        answer.error = restart(error)
    return answer


def _row(summary: IssueSummary, host: GitHubHost) -> SummaryRow:
    issue = IssueReference.from_slug(summary.slug, summary.number, host)
    return SummaryRow(
        slug=summary.slug,
        number=summary.number,
        url=issue.url,
        title=summary.title,
        status=summary.status,
        pull_request=summary.pull_request,
        pull_request_condition=summary.condition,
        updated_at=summary.updated_at,
    )
