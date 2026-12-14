"""Paged lists of issue cards, across repositories or in one.

A list asks the store for one page of summaries and reads the log of each
issue on it, for its card's trace; no other log is read. Its counts come
from one grouped query over the same scope. A poll passes the `as_of` of the
answer before as `since`, and gets only the issues saved since then.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Annotated, get_args

from pydantic import BaseModel, Field

from wonka.dashboard.api import IssueCard, read_card, restart
from wonka.dashboard.groups import (
    GROUPS,
    STALE_AFTER,
    Counts,
    counts_of,
    filters,
    status_filter,
)
from wonka.git import GITHUB_COM, GitHubHost, IssueReference
from wonka.store import (
    Checks,
    Mergeable,
    Review,
    SchemaChangedError,
    Store,
    SummaryFilter,
    SummarySort,
)

# The most rows one page holds, and how many it holds unless asked.
MAX_LIMIT = 200
LIMIT = 50


class ListParams(BaseModel):
    """What a list route takes as query parameters.

    `status` is a group of `Counts`, `all`, or a status a log records. `sort`
    is an order of the store's, newest or largest first with a leading `-`.
    `since` keeps only issues saved, or whose pull request was learned of, at
    or after it; `stale_after` is in seconds. `checks`, `review`, and
    `mergeable` keep only issues whose pull request was last learned to be so.
    """

    status: str = "open"
    repository: str | None = None
    q: str | None = None
    sort: str = "-updated"
    cursor: str | None = None
    limit: Annotated[int, Field(ge=1, le=MAX_LIMIT)] = LIMIT
    since: datetime | None = None
    checks: Checks | None = None
    review: Review | None = None
    mergeable: Mergeable | None = None
    stale_after: Annotated[int, Field(ge=1)] = int(STALE_AFTER.total_seconds())


class IssueList(BaseModel):
    """One page of cards, the cursor of the next, and the counts of its scope.

    `as_of` is when the answer was read, the `since` of the next poll.
    """

    repository: str | None
    status: str
    issues: list[IssueCard]
    cursor: str | None
    counts: Counts
    as_of: str
    error: str | None = None


def parse_sort(sort: str) -> tuple[SummarySort, bool]:
    """The store's order and whether it runs down; `ValueError` names others."""
    key = sort.removeprefix("-")
    if key not in get_args(SummarySort):
        orders = ", ".join(get_args(SummarySort))
        raise ValueError(f"No order {sort}. Sort by one of {orders}, with - first.")
    return key, sort.startswith("-")  # type: ignore[return-value]


def utc(moment: datetime) -> datetime:
    """A time from a request; one without a zone is UTC."""
    return moment if moment.tzinfo else moment.replace(tzinfo=UTC)


def scope_counts(
    store: Store, now: datetime, stale_after: timedelta, repository: str | None
) -> list[tuple[str, str | None, Counts]]:
    """Each repository's slug, last save, and counts of every group."""
    groups = filters(now, stale_after)
    rows = store.count_summaries(
        {name: groups[name] for name in GROUPS},
        SummaryFilter(repository=repository),
    )
    return [(row.slug, row.updated_at, counts_of(row)) for row in rows]


def issue_list(
    store: Store,
    params: ListParams,
    host: GitHubHost = GITHUB_COM,
    now: datetime | None = None,
) -> IssueList:
    """The page `params` asks for; `ValueError` names a bad sort or cursor."""
    now = now or datetime.now(UTC)
    sort, descending = parse_sort(params.sort)
    stale_after = timedelta(seconds=params.stale_after)
    empty = IssueList(
        repository=params.repository,
        status=params.status,
        issues=[],
        cursor=None,
        counts=Counts(),
        as_of=now.isoformat(timespec="seconds"),
    )
    if not store.exists():
        return empty
    where = replace(
        status_filter(params.status, now, stale_after),
        repository=params.repository,
        title=params.q or None,
        updated_since=None if params.since is None else utc(params.since),
    )
    for field in ("checks", "review", "mergeable"):
        if (value := getattr(params, field)) is not None:
            where = replace(where, **{field: frozenset({value})})
    try:
        page = store.summaries(where, sort, descending, params.cursor, params.limit)
        counts = Counts()
        for _, _, each in scope_counts(store, now, stale_after, params.repository):
            counts = counts.add(each)
        cards = [
            read_card(
                store, IssueReference.from_slug(row.slug, row.number, host)
            ).model_copy(update={"pull_request_condition": row.condition})
            for row in page.summaries
        ]
    except SchemaChangedError as error:
        return empty.model_copy(update={"error": restart(error)})
    return empty.model_copy(
        update={"issues": cards, "cursor": page.cursor, "counts": counts}
    )
