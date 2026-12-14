"""The groups of issues the dashboard counts and lists, as store filters.

A list's `status` names one of these groups, or a status as a log records
it. The overview and the sidebar count each group with one grouped query,
so every count matches the list it links to.
"""

from __future__ import annotations

from datetime import datetime, timedelta

from pydantic import BaseModel

from wonka.store import RepositoryCounts, SummaryFilter
from wonka.workspace.issue import RESTING_STATUSES

# An active issue with no save for this long is stale, unless `stale_after`
# says otherwise.
STALE_AFTER = timedelta(hours=2)
# The status that lists every issue, finished or not.
ALL = "all"
_RESTING = frozenset(RESTING_STATUSES)
# The issues that wait for a person, which the inbox lists.
WAITING = SummaryFilter(waiting=True, finished=False)


class Counts(BaseModel):
    """How many issues each group holds; `issues` counts them all.

    `running` counts the issues a call works on, `stale` those of them saved
    no later than `stale_after` ago. `waiting` ones wait for a person, and
    `pull_requests` are unfinished issues with a pull request. The merged
    ones count from midnight UTC, and from Monday's for `merged_week`. The
    last four count unfinished issues by what was last learned of their pull
    request: failing checks, changes requested, a conflict, or ready to merge
    with checks passing, approved, and no conflict.
    """

    issues: int = 0
    open: int = 0
    running: int = 0
    failed: int = 0
    waiting: int = 0
    pull_requests: int = 0
    merged_today: int = 0
    merged_week: int = 0
    stale: int = 0
    checks_failing: int = 0
    changes_requested: int = 0
    conflicts: int = 0
    ready: int = 0

    def add(self, other: Counts) -> Counts:
        return Counts(
            **{
                name: getattr(self, name) + getattr(other, name)
                for name in Counts.model_fields
            }
        )


# The groups, in the order `Counts` lists them after `issues`.
GROUPS = tuple(name for name in Counts.model_fields if name != "issues")


def filters(now: datetime, stale_after: timedelta) -> dict[str, SummaryFilter]:
    """Each group's filter at the moment `now`, a time in UTC."""
    today = now.replace(hour=0, minute=0, second=0, microsecond=0)
    week = today - timedelta(days=today.weekday())
    merged = frozenset({"merged"})
    return {
        "open": SummaryFilter(finished=False),
        "running": SummaryFilter(not_statuses=_RESTING),
        "failed": SummaryFilter(statuses=frozenset({"failed"})),
        "waiting": WAITING,
        "pull_requests": SummaryFilter(pull_request=True, finished=False),
        "merged_today": SummaryFilter(statuses=merged, finished_since=today),
        "merged_week": SummaryFilter(statuses=merged, finished_since=week),
        "stale": SummaryFilter(not_statuses=_RESTING, updated_before=now - stale_after),
        "checks_failing": SummaryFilter(finished=False, checks=frozenset({"failing"})),
        "changes_requested": SummaryFilter(
            finished=False, review=frozenset({"changes_requested"})
        ),
        "conflicts": SummaryFilter(finished=False, mergeable=frozenset({"conflict"})),
        "ready": SummaryFilter(
            finished=False,
            checks=frozenset({"passing"}),
            review=frozenset({"approved"}),
            mergeable=frozenset({"clean"}),
        ),
    }


def status_filter(status: str, now: datetime, stale_after: timedelta) -> SummaryFilter:
    """The filter of a list's `status`: a group, `all`, or a logged status."""
    if status == ALL:
        return SummaryFilter()
    group = filters(now, stale_after).get(status)
    if group is not None:
        return group
    return SummaryFilter(statuses=frozenset({status}))


def counts_of(row: RepositoryCounts) -> Counts:
    """A repository's counts of every group, as the store answered them."""
    return Counts(issues=row.issues, **row.counts)
