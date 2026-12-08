"""The operations view's health: what slows Wonka down, in four parts.

Each part answers on its own, so one that fails to read still leaves the
others shown, and says whether it is `ok`: no webhook delivery waits longer
than `DELIVERY_LATE`, no model is out, every working issue is held by a
live process, and no local `wonka doctor` check fails. The checks run with
no network request and are kept for `CHECKS_KEPT`.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TypeVar

from pydantic import BaseModel

from wonka.doctor.checklist import Result, State
from wonka.git import GITHUB_COM, GitHubHost, IssueReference
from wonka.serve.store import pending_times
from wonka.store import Outage, Store, SummaryFilter
from wonka.workspace.issue import RESTING_STATUSES

# A webhook delivery waiting longer than this makes its part fail.
DELIVERY_LATE = timedelta(minutes=10)
# How long the local checks' results are kept before they run again.
CHECKS_KEPT = timedelta(minutes=1)
# How many working issues the held part names at most, oldest save first.
HELD_LISTED = 100
_WORKING = SummaryFilter(not_statuses=frozenset(RESTING_STATUSES))


class Deliveries(BaseModel):
    """The deliveries `wonka serve` accepted and has not finished, and when
    the oldest came; `late_after` is `DELIVERY_LATE` in seconds."""

    ok: bool = True
    pending: int = 0
    oldest_at: str | None = None
    oldest_seconds: int | None = None
    late_after: int = int(DELIVERY_LATE.total_seconds())
    error: str | None = None


class Outages(BaseModel):
    """Each model that is out, the longest out first."""

    ok: bool = True
    outages: list[Outage] = []
    error: str | None = None


class HeldIssue(BaseModel):
    """An issue in a working status or held by a process: its step, since
    when, and whether a live process holds it. A working issue no process
    holds was left by one that died."""

    slug: str
    number: int
    url: str
    title: str | None
    status: str | None
    step: str | None
    since: str | None
    seconds: int | None
    held: bool


class Held(BaseModel):
    ok: bool = True
    issues: list[HeldIssue] = []
    error: str | None = None


class Check(BaseModel):
    """One local check: `PASS`, `FAIL`, `WARN`, or `NOT VERIFIED`."""

    state: str
    name: str
    detail: str


class Checks(BaseModel):
    """The local `wonka doctor` checks, and when they last ran."""

    ok: bool = True
    checks: list[Check] = []
    checked_at: str | None = None
    error: str | None = None


class Health(BaseModel):
    """Every part; `ok` when all of them are."""

    ok: bool
    deliveries: Deliveries
    outages: Outages
    held: Held
    checks: Checks


def _no_budget() -> int | None:
    return None


@dataclass(frozen=True)
class Sources:
    """What the operations view reads beside the store: the workspace folder
    `wonka serve` keeps its deliveries in, the `[budget]` limit, and the local
    checks. A part without its source answers empty."""

    workspace: Callable[[], Path] | None = None
    budget: Callable[[], int | None] = _no_budget
    checks: Callable[[], list[Result]] | None = None


class CheckCache:
    """The local checks' results, run again once `CHECKS_KEPT` has passed.

    One request runs them while the others wait for its results.
    """

    def __init__(
        self,
        run: Callable[[], list[Result]],
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._run = run
        self._clock = clock
        self._lock = threading.Lock()
        self._kept: tuple[float, datetime, list[Result]] | None = None

    def results(self) -> tuple[datetime, list[Result]]:
        """When the kept results ran, and the results."""
        with self._lock:
            now = self._clock()
            kept = self._kept
            if kept is None or now - kept[0] >= CHECKS_KEPT.total_seconds():
                kept = self._kept = (now, datetime.now(UTC), self._run())
            return kept[1], kept[2]


Part = TypeVar("Part", Deliveries, Outages, Held, Checks)


def answered(empty: Part, read: Callable[[], Part]) -> Part:
    """The part `read` gives, or `empty` failing with why it could not."""
    try:
        return read()
    except Exception as error:  # one part failing must not hide the others
        return empty.model_copy(update={"ok": False, "error": str(error)})


def deliveries(workspace: Path | None, now: datetime | None = None) -> Deliveries:
    """The deliveries waiting under `workspace`, at `now`."""
    if workspace is None:
        return Deliveries()
    now = now or datetime.now(UTC)
    times = pending_times(workspace)
    if not times:
        return Deliveries()
    waited = int((now - times[0]).total_seconds())
    return Deliveries(
        ok=waited <= DELIVERY_LATE.total_seconds(),
        pending=len(times),
        oldest_at=times[0].isoformat(timespec="seconds"),
        oldest_seconds=max(waited, 0),
    )


def outages(store: Store) -> Outages:
    found = store.outages() if store.exists() else []
    return Outages(ok=not found, outages=found)


def held(
    store: Store, host: GitHubHost = GITHUB_COM, now: datetime | None = None
) -> Held:
    """The working issues and those a process holds, with their last step."""
    if not store.exists():
        return Held()
    now = now or datetime.now(UTC)
    holding = set(store.held_issues())
    rows: dict[IssueReference, tuple[str | None, str | None, str | None]] = {
        IssueReference.from_slug(summary.slug, summary.number, host): (
            summary.title,
            summary.status,
            summary.updated_at,
        )
        for summary in store.summaries(
            _WORKING, "updated", descending=False, limit=HELD_LISTED
        ).summaries
    }
    for issue in sorted(holding - set(rows), key=lambda issue: issue.url):
        rows[issue] = (None, None, None)
    issues = [
        _held_issue(store, issue, *row, held=issue in holding, now=now)
        for issue, row in rows.items()
    ]
    return Held(ok=all(issue.held for issue in issues), issues=issues)


def _held_issue(
    store: Store,
    issue: IssueReference,
    title: str | None,
    status: str | None,
    saved: str | None,
    *,
    held: bool,
    now: datetime,
) -> HeldIssue:
    step = store.last_step(issue) or {}
    name, started = step.get("step"), step.get("started_at")
    since = started if isinstance(started, str) else saved
    seconds = (
        None
        if since is None
        else max(int((now - datetime.fromisoformat(since)).total_seconds()), 0)
    )
    return HeldIssue(
        slug=issue.slug,
        number=issue.number,
        url=issue.url,
        title=title,
        status=status,
        step=name if isinstance(name, str) else status,
        since=since,
        seconds=seconds,
        held=held,
    )


def checks(cache: CheckCache | None) -> Checks:
    """The kept local checks, run first when none are kept or they expired."""
    if cache is None:
        return Checks()
    ran, results = cache.results()
    return Checks(
        ok=not any(result.state is State.FAIL for result in results),
        checks=[
            Check(state=result.state.value, name=result.name, detail=result.detail)
            for result in results
        ],
        checked_at=ran.isoformat(timespec="seconds"),
    )
