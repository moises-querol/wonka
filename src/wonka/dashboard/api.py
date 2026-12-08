"""The dashboard's data: the store's issues as the JSON the page shows.

Every function here only reads the store, and never raises on a bad log: an
issue whose log is missing or unreadable becomes an error card. A store that
does not exist yet is never opened, so the dashboard creates no database.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Literal

from pydantic import BaseModel

from wonka.git import GITHUB_COM, GitHubHost, IssueReference
from wonka.store import SchemaChangedError, Store
from wonka.workspace.issue import CLEAN_OUTCOMES, RESTING_STATUSES
from wonka.workspace.log import FINISHED, UNREADABLE, unread_version

# How a step of an issue's trace ended, or that it is going on now.
StepState = Literal["passed", "failed", "running", "not_reached"]
# A repository's state: an issue is running, one failed, or none of the two.
RepositoryState = Literal["running", "failed", "passed"]
# The routes of the views the sidebar's entries open.
REPOSITORY_ROUTE = "/api/repositories/{slug}"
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
    """One issue of a repository's view.

    `active` says a call is working on the issue now. A card whose log is
    missing or unreadable holds only its number, URL, and `error`.
    """

    number: int
    url: str
    title: str | None = None
    status: str | None = None
    updated_at: str | None = None
    current_step: str | None = None
    step_error: str | None = None
    active: bool = False
    pull_request_url: str | None = None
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
    """The sidebar's entries, or the error that stops the whole page."""

    entries: list[SidebarEntry]
    error: str | None = None


class RepositoryView(BaseModel):
    """A repository's issue cards, or the error that stops the whole page."""

    kind: Literal["repository"] = "repository"
    slug: str
    issues: list[IssueCard]
    error: str | None = None


def sidebar(
    store: Store, host: GitHubHost = GITHUB_COM, show_all: bool = False
) -> Sidebar:
    """One entry per repository with issues in the store.

    The state and count cover the issues the view shows: finished ones only
    with `show_all`. The last update covers every issue of the repository.
    """
    try:
        cards = _cards(store, host)
    except SchemaChangedError as error:
        return Sidebar(entries=[], error=restart(error))
    entries = []
    for slug, issues in cards.items():
        shown = [card for card in issues if show_all or not _finished(card)]
        times = [card.updated_at for card in issues if card.updated_at]
        entries.append(
            SidebarEntry(
                kind="repository",
                id=slug,
                label=slug,
                route=REPOSITORY_ROUTE.format(slug=slug),
                state=_repository_state(shown),
                issues=len(shown),
                updated_at=max(times, default=None),
            )
        )
    return Sidebar(entries=entries)


def repository(
    store: Store, slug: str, host: GitHubHost = GITHUB_COM, show_all: bool = False
) -> RepositoryView | None:
    """The cards of the repository's issues, or None if it has none stored.

    Finished issues are left out unless `show_all` asks for them.
    """
    try:
        cards = _cards(store, host, only=slug)
    except SchemaChangedError as error:
        return RepositoryView(slug=slug, issues=[], error=restart(error))
    if slug not in cards:
        return None
    issues = [card for card in cards[slug] if show_all or not _finished(card)]
    return RepositoryView(slug=slug, issues=issues)


def restart(error: SchemaChangedError) -> str:
    """What a page says when the store's schema changed under it."""
    return f"{error} Restart the dashboard."


def _cards(
    store: Store, host: GitHubHost, only: str | None = None
) -> dict[str, list[IssueCard]]:
    """Every stored issue's card, by repository, or only those of the `only`
    repository; nothing if no store exists."""
    if not store.exists():
        return {}
    cards: dict[str, list[IssueCard]] = {}
    for slug, number in store.issues(only):
        issue = IssueReference.from_slug(slug, number, host)
        cards.setdefault(slug, []).append(_card(store, issue))
    return cards


def _finished(card: IssueCard) -> bool:
    return card.status in FINISHED


def _repository_state(cards: list[IssueCard]) -> RepositoryState:
    if any(card.active for card in cards):
        return "running"
    if any(card.error or card.status == "failed" for card in cards):
        return "failed"
    return "passed"


def _card(store: Store, issue: IssueReference) -> IssueCard:
    """The issue's card; `SchemaChangedError` stops the whole page."""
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
    return IssueCard(number=issue.number, url=issue.url, error=error)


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
