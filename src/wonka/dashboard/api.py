"""The dashboard's data: the store's issues as the JSON the page shows.

Every function here only reads the store, and never raises on a bad log: an
issue whose log is missing or unreadable becomes an error card. A store that
does not exist yet is never opened, so the dashboard creates no database.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any, Literal

from pydantic import BaseModel

from wonka.dashboard.groups import STALE_AFTER, Counts, counts_of, filters
from wonka.git import GITHUB_COM, GitHubHost, IssueReference
from wonka.store import PullRequestCondition, SchemaChangedError, Store
from wonka.workspace.issue import CLEAN_OUTCOMES, RESTING_STATUSES
from wonka.workspace.log import UNREADABLE, unread_version

# How a step of an issue's trace ended, or that it is going on now.
StepState = Literal["passed", "failed", "running", "not_reached"]
# A repository's state: an issue is running, one failed, or none of the two.
RepositoryState = Literal["running", "failed", "passed"]
# The routes of the views the sidebar's entries open.
REPOSITORY_ROUTE = "/api/repositories/{slug}"
# The groups the sidebar counts: a repository's state, and the navigation's.
_SIDEBAR_GROUPS = ("open", "running", "failed", "pull_requests", "waiting")
# The refactor outcomes that kept the work as it should be.
_KEPT_REFACTORS = ("applied", "nothing")


class Step(BaseModel):
    """One step of a trace: its state, what it ended with, and its link."""

    state: StepState
    detail: str | None = None
    url: str | None = None


class RoundTrace(BaseModel):
    """One round of a run, with its tests and its review."""

    number: int
    state: StepState
    tests: StepState
    review: StepState


class RunTrace(BaseModel):
    """One run: its rounds, then its refactor."""

    number: int
    trigger: str | None
    state: StepState
    outcome: str | None
    rounds: list[RoundTrace]
    refactor: Step


class Trace(BaseModel):
    """An issue's steps in order: planning, each run, then the pull request."""

    planning: Step
    runs: list[RunTrace]
    pull_request: Step


class IssueCard(BaseModel):
    """One issue of a list, of its repository `slug`.

    `active` says a call is working on the issue now. A card whose log is
    missing or unreadable holds only its slug, number, URL, and `error`.
    `pull_request_condition` is what serve and clean last learned of its
    pull request, from the store, not GitHub.
    """

    slug: str
    number: int
    url: str
    title: str | None = None
    status: str | None = None
    updated_at: str | None = None
    current_step: str | None = None
    step_error: str | None = None
    active: bool = False
    pull_request_url: str | None = None
    pull_request_condition: PullRequestCondition | None = None
    trace: Trace | None = None
    error: str | None = None


class SidebarEntry(BaseModel):
    """One entry of the sidebar, and the JSON route of the view it opens.

    Repositories are the one kind so far; another panel is one more kind with
    its own route.
    """

    kind: Literal["repository"]
    id: str
    label: str
    route: str
    state: RepositoryState
    issues: int
    updated_at: str | None


class Sidebar(BaseModel):
    """The sidebar's entries, or the error that stops the whole page.

    `counts` sums every repository's, for the counts of the navigation:
    `open`, `pull_requests` and `waiting` among them.
    """

    entries: list[SidebarEntry]
    counts: Counts = Counts()
    error: str | None = None


def sidebar(
    store: Store,
    host: GitHubHost = GITHUB_COM,
    show_all: bool = False,
    now: datetime | None = None,
) -> Sidebar:
    """One entry per repository with issues in the store, read from counts.

    The state and count cover the issues the view shows: finished ones only
    with `show_all`. The last update covers every issue of the repository.
    No log is read.
    """
    if not store.exists():
        return Sidebar(entries=[])
    groups = filters(now or datetime.now(UTC), STALE_AFTER)
    try:
        rows = store.count_summaries({name: groups[name] for name in _SIDEBAR_GROUPS})
    except SchemaChangedError as error:
        return Sidebar(entries=[], error=restart(error))
    counts = Counts()
    for row in rows:
        counts = counts.add(counts_of(row))
    return Sidebar(
        counts=counts,
        entries=[
            SidebarEntry(
                kind="repository",
                id=row.slug,
                label=row.slug,
                route=REPOSITORY_ROUTE.format(slug=row.slug),
                state=repository_state(counts_of(row)),
                issues=row.issues if show_all else row.counts["open"],
                updated_at=row.updated_at,
            )
            for row in rows
        ],
    )


def repository_state(counts: Counts) -> RepositoryState:
    """Running while any issue is, else failed while any failed."""
    if counts.running:
        return "running"
    return "failed" if counts.failed else "passed"


def restart(error: SchemaChangedError) -> str:
    """What a page says when the store's schema changed under it."""
    return f"{error} Restart the dashboard."


def read_card(store: Store, issue: IssueReference) -> IssueCard:
    """The issue's card from its log; `SchemaChangedError` stops the page."""
    try:
        log = store.log(issue)
    except UNREADABLE as error:
        return _error_card(issue, f"The log is unreadable: {error}")
    return card_of(issue, log)


def card_of(issue: IssueReference, log: Mapping[str, Any] | None) -> IssueCard:
    """The card of the issue's log, or an error card when it cannot be read.

    It catches what a bad log raises, as `wonka status` does, so one issue
    never stops the others.
    """
    if log is None:
        return _error_card(issue, "The log is missing.")
    try:
        if (problem := unread_version(log)) is not None:
            raise ValueError(f"The log {problem}.")
        return _read_card(issue, log)
    except UNREADABLE as error:
        return _error_card(issue, f"The log is unreadable: {error}")


def _error_card(issue: IssueReference, error: str) -> IssueCard:
    return IssueCard(slug=issue.slug, number=issue.number, url=issue.url, error=error)


def _read_card(issue: IssueReference, log: Mapping[str, Any]) -> IssueCard:
    """The card of a log of this version; raises on a field of the wrong type."""
    status = log["status"]
    if not isinstance(status, str):
        raise TypeError(f"status is {status!r}, not a string")
    details = log.get("issue") or {}
    pull_request = log.get("pull_request")
    pull_request_url = None if pull_request is None else pull_request["url"]
    last_step = log.get("last_step") or {}
    active = status not in RESTING_STATUSES
    return IssueCard(
        slug=issue.slug,
        number=issue.number,
        url=details.get("url") or issue.url,
        title=details.get("title"),
        status=status,
        updated_at=log.get("updated_at"),
        current_step=last_step.get("step"),
        step_error=last_step.get("error"),
        active=active,
        pull_request_url=pull_request_url,
        trace=Trace(
            planning=_planning(log, status),
            runs=[_run(run, active, run is log["runs"][-1]) for run in log["runs"]],
            pull_request=Step(
                state=_pull_request_state(status, pull_request_url),
                url=pull_request_url,
            ),
        ),
    )


def _planning(log: Mapping[str, Any], status: str) -> Step:
    """The planning step, from the issue's latest planning entry.

    An entry with no `finished_at` is running: planning goes on, or its
    process died. One that hit a step or time limit failed, and so did one
    that left the issue `failed` before any run, as planning marks it until
    the plan is written. With no entry, a plan was given another way once
    the issue left `new` and `failed`.
    """
    entries = log.get("planning") or []
    if not entries:
        planned = log["runs"] or status not in ("new", "failed")
        return Step(state="passed" if planned else "not_reached")
    entry = entries[-1]
    if "finished_at" not in entry:
        return Step(state="running")
    if "limit" in entry:
        return Step(state="failed", detail=f"{entry['limit']} limit")
    if status == "failed" and not log["runs"]:
        return Step(state="failed")
    return Step(state="passed")


def _run(run: Mapping[str, Any], active: bool, latest: bool) -> RunTrace:
    """A run's trace.

    A run with no `finished_at` is running while it is the issue's latest run
    and the issue is active; otherwise its process died, and it failed. A
    finished run passed when its outcome is a clean one, such as `published`.
    """
    outcome = run.get("outcome")
    if run.get("finished_at") is None:
        state: StepState = "running" if active and latest else "failed"
    else:
        state = "passed" if outcome in CLEAN_OUTCOMES else "failed"
    rounds = run["rounds"]
    return RunTrace(
        number=run["run"],
        trigger=run.get("trigger"),
        state=state,
        outcome=outcome,
        rounds=[
            _round(entry, state == "running" and entry is rounds[-1])
            for entry in rounds
        ],
        refactor=_refactor(run.get("refactor"), state),
    )


def _round(entry: Mapping[str, Any], live: bool) -> RoundTrace:
    """A round's trace; `live` says it is the latest round of a running run.

    Tests passed on exit code 0 and failed on any other or none. A missing
    part of a live round is running when the part before it is done, and not
    reached otherwise. A round passed on a passed review, failed on a failed
    part, and also failed when it ended without a passed review.
    """
    tests = entry.get("tests")
    review = entry.get("review")
    if tests is None:
        tests_state: StepState = "running" if live else "not_reached"
    elif "started_at" in tests and "finished_at" not in tests:
        tests_state = "running"
    else:
        tests_state = "passed" if tests["exit_code"] == 0 else "failed"
    if review is None:
        review_state: StepState = (
            "running" if live and tests_state == "passed" else "not_reached"
        )
    else:
        review_state = "passed" if review["passed"] else "failed"
    states = (tests_state, review_state)
    if "failed" in states:
        state: StepState = "failed"
    elif review_state == "passed":
        state = "passed"
    else:
        state = "running" if live else "failed"
    return RoundTrace(
        number=entry["round"], state=state, tests=tests_state, review=review_state
    )


def _refactor(entry: Mapping[str, Any] | None, run_state: StepState) -> Step:
    """The run's refactor: passed when applied or when nothing needed it,
    failed when reverted, and running with no outcome yet while the run
    runs."""
    if entry is None:
        return Step(state="not_reached")
    outcome = entry.get("outcome")
    if outcome is None:
        return Step(state="running" if run_state == "running" else "failed")
    return Step(
        state="passed" if outcome in _KEPT_REFACTORS else "failed", detail=outcome
    )


def _pull_request_state(status: str, url: str | None) -> StepState:
    """Passed once the log records a pull request, failed if it closed
    unmerged, and running while the work is being published."""
    if status == "closed":
        return "failed"
    if url is not None:
        return "passed"
    return "running" if status == "publishing" else "not_reached"
