"""The pull requests list: every pull request Wonka opened, across repositories.

An issue whose log records a pull request is one row, read from its stored
columns only, never its log. `view` picks the open ones, all of them, or
those opened or merged today, from midnight UTC. A poll passes the `as_of` of
the answer before as `since`: it gets the rows saved since that its view
shows, and in `left` the ones saved since that it no longer shows, such as an
open pull request that merged, so the page drops them without reading the
page again.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime
from typing import Annotated, Literal

from pydantic import BaseModel, Field

from wonka.dashboard.api import restart
from wonka.dashboard.groups import STALE_AFTER, filters
from wonka.dashboard.lists import LIMIT, MAX_LIMIT, parse_sort, utc
from wonka.git import GITHUB_COM, GitHubHost, IssueReference
from wonka.store import (
    IssueSummary,
    PullRequestCondition,
    SchemaChangedError,
    Store,
    SummaryFilter,
)
from wonka.workspace.log import FINISHED

# The pull requests a list shows: open ones, all, or opened or merged today.
View = Literal["open", "all", "opened_today", "merged_today"]
# A pull request is open until its issue is saved merged or closed.
State = Literal["open", "merged", "closed"]
# What a view no longer shows of the rows saved since a poll's last answer.
_LEAVING: dict[str, SummaryFilter] = {
    "open": SummaryFilter(pull_request=True, finished=True),
}


class PullRequestParams(BaseModel):
    """What the list route takes as query parameters.

    `q` is part of the title, `repository` an `<owner>/<repository>` slug.
    `sort`, `cursor`, `limit`, and `since` are those of the issue lists.
    """

    view: View = "open"
    repository: str | None = None
    q: str | None = None
    sort: str = "-updated"
    cursor: str | None = None
    limit: Annotated[int, Field(ge=1, le=MAX_LIMIT)] = LIMIT
    since: datetime | None = None


class PullRequestRow(BaseModel):
    """One pull request `number` of repository `slug`, opened for `issue`.

    `title` is its issue's, and `status` Wonka's status for the issue.
    `opened_at` is when the run that opened it finished, `finished_at` when
    the issue was first saved merged or closed.
    """

    slug: str
    number: int
    url: str
    issue: int
    issue_url: str
    title: str | None
    status: str | None
    state: State
    opened_at: str | None
    updated_at: str
    finished_at: str | None
    condition: PullRequestCondition | None


class PullRequestCounts(BaseModel):
    """How many pull requests each view holds, within the repository and
    search the list was asked for."""

    open: int = 0
    opened_today: int = 0
    merged_today: int = 0
    all: int = 0


class PullRequestList(BaseModel):
    """One page of pull requests, the cursor of the next, and the counts.

    `as_of` is when the answer was read, the `since` of the next poll; `left`
    is empty unless `since` was given.
    """

    view: View
    repository: str | None
    pull_requests: list[PullRequestRow]
    left: list[PullRequestRow]
    cursor: str | None
    counts: PullRequestCounts
    as_of: str
    error: str | None = None


def views(now: datetime) -> dict[str, SummaryFilter]:
    """Each view's filter at the moment `now`, as the overview counts them."""
    groups = filters(now, STALE_AFTER)
    today = now.replace(hour=0, minute=0, second=0, microsecond=0)
    return {
        "open": groups["pull_requests"],
        "all": SummaryFilter(pull_request=True),
        "opened_today": SummaryFilter(pull_request=True, opened_since=today),
        "merged_today": replace(groups["merged_today"], pull_request=True),
    }


def row_of(summary: IssueSummary, host: GitHubHost = GITHUB_COM) -> PullRequestRow:
    """The row of an issue's summary; the issue must have a pull request."""
    if summary.pull_request is None:
        raise ValueError(f"{summary.slug}#{summary.number} has no pull request.")
    state: State = "open"
    if summary.status in FINISHED:
        state = "merged" if summary.status == "merged" else "closed"
    return PullRequestRow(
        slug=summary.slug,
        number=summary.pull_request,
        url=f"{host.web_url}/{summary.slug}/pull/{summary.pull_request}",
        issue=summary.number,
        issue_url=IssueReference.from_slug(summary.slug, summary.number, host).url,
        title=summary.title,
        status=summary.status,
        state=state,
        opened_at=summary.opened_at,
        updated_at=summary.updated_at,
        finished_at=summary.finished_at,
        condition=summary.condition,
    )


def pull_request_list(
    store: Store,
    params: PullRequestParams,
    host: GitHubHost = GITHUB_COM,
    now: datetime | None = None,
) -> PullRequestList:
    """The page `params` asks for; `ValueError` names a bad sort or cursor."""
    now = now or datetime.now(UTC)
    sort, descending = parse_sort(params.sort)
    empty = PullRequestList(
        view=params.view,
        repository=params.repository,
        pull_requests=[],
        left=[],
        cursor=None,
        counts=PullRequestCounts(),
        as_of=now.isoformat(timespec="seconds"),
    )
    if not store.exists():
        return empty
    named = views(now)
    scope = SummaryFilter(repository=params.repository, title=params.q or None)
    since = None if params.since is None else utc(params.since)

    def within(where: SummaryFilter) -> SummaryFilter:
        return replace(
            where, repository=scope.repository, title=scope.title, updated_since=since
        )

    try:
        page = store.summaries(
            within(named[params.view]), sort, descending, params.cursor, params.limit
        )
        left: list[IssueSummary] = []
        leaving = _LEAVING.get(params.view)
        if since is not None and leaving is not None:
            left = store.summaries(
                within(leaving), sort, descending, None, MAX_LIMIT
            ).summaries
        totals = dict.fromkeys(PullRequestCounts.model_fields, 0)
        for row in store.count_summaries(named, scope):
            for name, count in row.counts.items():
                totals[name] += count
    except SchemaChangedError as error:
        return empty.model_copy(update={"error": restart(error)})
    return empty.model_copy(
        update={
            "pull_requests": [row_of(each, host) for each in page.summaries],
            "left": [row_of(each, host) for each in left],
            "cursor": page.cursor,
            "counts": PullRequestCounts(**totals),
        }
    )
