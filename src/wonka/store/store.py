"""The interface to Wonka's state: logs, plans, lessons, and the rest.

It is the only way any other module reads or writes that state. It names the
operations Wonka needs and exposes no query language, transaction, or
connection, so a later implementation on another database changes only the
store. Each operation that reads before it writes is atomic within itself.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Callable, Mapping, Sequence
from contextlib import AbstractContextManager
from dataclasses import dataclass, replace
from datetime import date, datetime
from typing import Literal

from wonka.git import IssueReference
from wonka.workspace.log import LessonKind

# Where a lesson came from: an issue Wonka learned it on, a compilation of
# older lessons, or a person.
LessonOrigin = Literal["learned", "compiled", "person"]
# Why a model is out: its provider refused for lack of credit, was down,
# limited the rate, or rejected the key.
OutageReason = Literal["out_of_credit", "unavailable", "rate_limited", "unauthorized"]
# How a finished issue's pull request ended.
Outcome = Literal["merged", "closed"]
# What issue summaries can be sorted by. Ties fall back to the issue's row,
# so every order is total and a cursor resumes it exactly.
SummarySort = Literal["updated", "created", "number", "title", "status", "repository"]
# A pull request's checks, its review, and whether it merges without conflict.
Checks = Literal["passing", "failing", "pending"]
Review = Literal["approved", "changes_requested", "none"]
Mergeable = Literal["clean", "conflict", "unknown"]


class IssueHeldError(ValueError):
    """Another process holds the issue."""


class SchemaChangedError(Exception):
    """The database's schema is not the one this Wonka reads.

    A newer Wonka upgraded it while this process ran, so the process must stop
    and run again on the new version. It is no `ValueError`, so a command that
    goes on past the failure of one issue stops on it instead.
    """


@dataclass(frozen=True)
class Lesson:
    """A lesson's rule, and where it came from.

    `text` is the rule alone, such as `- Always run the tests.`. A learned
    lesson names the issue it was learned on in `source`, and `source_url`
    the review comment or CI run it came from, when known.
    """

    text: str
    origin: LessonOrigin
    source: IssueReference | None = None
    source_url: str | None = None


@dataclass(frozen=True)
class Outage:
    """A model that is out, why, and since when.

    `since` is an ISO 8601 time in UTC; `detail` says more, such as the
    provider's message, with credentials redacted.
    """

    model: str
    since: str
    reason: OutageReason = "out_of_credit"
    detail: str | None = None


# What `Store.usage` adds rows up by, besides the repository they changed.
UsageGroup = Literal["day", "hour", "model", "role", "issue"]


@dataclass(frozen=True, kw_only=True)
class UsageCounts:
    """What model calls used: their requests, seconds, and tokens by kind.

    `input` leaves out the tokens read from and written to the provider's
    cache, and `output` includes `reasoning`.
    """

    requests: int = 0
    failed: int = 0
    seconds: float = 0
    input: int = 0
    output: int = 0
    reasoning: int = 0
    cache_read: int = 0
    cache_write: int = 0

    @property
    def tokens(self) -> int:
        """Every token a provider bills."""
        return self.input + self.output + self.cache_read + self.cache_write


@dataclass(frozen=True)
class UsageRow(UsageCounts):
    """What one role used of one model at one effort on an issue in an hour.

    `hour` is UTC, such as `2026-01-31T17`; `effort` is empty when none was sent.
    """

    hour: str
    role: str
    model: str
    effort: str


@dataclass(frozen=True)
class UsageTotal(UsageCounts):
    """What issues changing a repository used, for one `label` of a group."""

    repository: str
    label: str


@dataclass(frozen=True)
class HistoryRow:
    """What one model spent on one finished issue, and how long the issue took.

    `model` is the label the log records, such as `anthropic:claude-x`. The
    other fields are the issue's, the same on each of its models' rows:
    `toolchains` its runs used, sorted; `runs` and `working_seconds`, Wonka's
    own time on it; and `review_rounds`, the reviews on its pull request that
    commented or asked for changes. Times are ISO 8601 UTC, or None when
    unknown; `started_at` is when Wonka first worked on it and `ended_at` when
    its pull request merged or closed.
    """

    slug: str
    number: int
    model: str
    tokens: int
    outcome: Outcome
    planned_size: str | None = None
    measured_size: str | None = None
    toolchains: tuple[str, ...] = ()
    runs: int = 0
    working_seconds: int = 0
    review_rounds: int = 0
    pull_request: int | None = None
    issue_opened_at: str | None = None
    started_at: str | None = None
    pull_request_opened_at: str | None = None
    ended_at: str | None = None


@dataclass(frozen=True)
class HistoryKey:
    """The merged issues of one planned size, model label, and toolchain among
    the issue's."""

    size: str
    model: str
    toolchain: str


@dataclass(frozen=True)
class MergedRow:
    """What one model spent on one merged issue, and when it started and ended."""

    tokens: int
    working_seconds: int
    started_at: str | None
    ended_at: str | None


@dataclass(frozen=True)
class RecordedPullRequest:
    """An issue's pull request as its log records it: `slug` is the
    repository the pull request is in, which the issue changes."""

    issue: IssueReference
    slug: str
    number: int


@dataclass(frozen=True)
class PullRequestCondition:
    """What Wonka last learned of an issue's pull request.

    Each of `checks`, `review`, and `mergeable` is None until learned, and
    its `_at` is the ISO 8601 UTC time it last changed.
    """

    checks: Checks | None = None
    checks_at: str | None = None
    review: Review | None = None
    review_at: str | None = None
    mergeable: Mergeable | None = None
    mergeable_at: str | None = None

    def learned(
        self,
        at: str,
        checks: Checks | None = None,
        review: Review | None = None,
        mergeable: Mergeable | None = None,
    ) -> PullRequestCondition:
        """This condition with each value given; one that changes is dated `at`."""
        changes: dict[str, str] = {}
        for name, value in (
            ("checks", checks),
            ("review", review),
            ("mergeable", mergeable),
        ):
            if value is not None and value != getattr(self, name):
                changes[name] = value
                changes[f"{name}_at"] = at
        return replace(self, **changes)  # type: ignore[arg-type]


@dataclass(frozen=True)
class SummaryFilter:
    """Which issues a summary covers: every field given must hold.

    `statuses` matches an issue whose status is any of them, `not_statuses`
    one whose status is set and none of them. `finished` matches on whether
    the issue was saved merged or closed, `title` on a case-insensitive part
    of its title. `checks`, `review`, and `mergeable` match an issue whose
    pull request was last learned to be in any of them. Times compare with
    when the issue was last saved, or first saved merged or closed;
    `updated_since` matches too an issue whose pull request was learned of
    since.
    """

    repository: str | None = None
    statuses: frozenset[str] = frozenset()
    not_statuses: frozenset[str] = frozenset()
    finished: bool | None = None
    waiting: bool | None = None
    pull_request: bool | None = None
    title: str | None = None
    checks: frozenset[Checks] = frozenset()
    review: frozenset[Review] = frozenset()
    mergeable: frozenset[Mergeable] = frozenset()
    updated_since: datetime | None = None
    updated_before: datetime | None = None
    finished_since: datetime | None = None


# The filter that matches every issue.
EVERY_ISSUE = SummaryFilter()


@dataclass(frozen=True)
class RunSummary:
    """An issue's latest run, as its columns hold it."""

    run: int
    trigger: str | None
    started_at: str | None
    finished_at: str | None
    outcome: str | None


@dataclass(frozen=True)
class IssueSummary:
    """One issue as its stored columns hold it, without its log.

    `title`, `status`, `pull_request` (a number) and `waiting` (the situation
    it waits for a person in) are None until a log records them. Times are
    ISO 8601 UTC: `updated_at` is its last save, `finished_at` its first save
    merged or closed. `runs` counts its runs; `last_run` is the latest one.
    `condition` is what was learned of its pull request, None while nothing.
    """

    slug: str
    number: int
    title: str | None
    status: str | None
    pull_request: int | None
    waiting: str | None
    created_at: str
    updated_at: str
    finished_at: str | None
    runs: int = 0
    last_run: RunSummary | None = None
    condition: PullRequestCondition | None = None


@dataclass(frozen=True)
class SummaryPage:
    """One page of summaries, and the cursor of the next, None after the last."""

    summaries: list[IssueSummary]
    cursor: str | None


@dataclass(frozen=True)
class RepositoryCounts:
    """How many of a repository's issues each named filter matches.

    `issues` counts every issue the counts cover; `updated_at` is the last
    save of any of them.
    """

    slug: str
    issues: int
    counts: dict[str, int]
    updated_at: str | None


@dataclass(frozen=True)
class WaitingIssue:
    """An unfinished issue that waits for a person, as its columns hold it.

    `situation` is what it waits in; `phase`, `next_step`, and `since` (when
    it began to wait, ISO 8601) are None where its `waiting` lacks them.
    `issue_url` and `pull_request_url` are the URLs its log records, if any.
    """

    slug: str
    number: int
    title: str | None
    situation: str
    phase: str | None
    next_step: str | None
    since: str | None
    issue_url: str | None
    pull_request_url: str | None


class Store(ABC):
    """Wonka's state, kept per issue, per repository, and for the workspace.

    An issue is named by its repository and number; a repository by its
    `<owner>/<repository>` slug. Both are on the store's one GitHub host,
    whatever host a reference names.
    """

    @abstractmethod
    def exists(self) -> bool:
        """Whether the store was created, as its first operation does; asking
        creates nothing."""

    # Issues.

    @abstractmethod
    def issues(self, slug: str | None = None) -> list[tuple[str, int]]:
        """The `(slug, number)` of every issue with a stored log or plan, by
        slug and then number; only those of the repository `slug` if given."""

    @abstractmethod
    def unfinished(self, slug: str | None = None) -> list[tuple[str, int]]:
        """The `(slug, number)` of every issue with a stored log or plan that
        has not finished, ordered as `issues`; only those of the repository
        `slug` if given. No log is read."""

    @abstractmethod
    def finished(self, updated_before: datetime | None = None) -> list[tuple[str, int]]:
        """The `(slug, number)` of every finished issue, ordered as `issues`;
        only those last updated at or before `updated_before` if given. No log
        is read."""

    @abstractmethod
    def parent(self, issue: IssueReference) -> IssueReference | None:
        """The issue `set_parent` made `issue` a sub-issue of, on the host of
        `issue`, or None."""

    @abstractmethod
    def log(self, issue: IssueReference) -> dict[str, object] | None:
        """The issue's log, or None when none was saved."""

    @abstractmethod
    def save_log(self, issue: IssueReference, log: Mapping[str, object]) -> None:
        """Replace the issue's log as a whole."""

    @abstractmethod
    def add_code_step(
        self, issue: IssueReference, step: Mapping[str, object], run: int | None
    ) -> int:
        """Keep a process that started running the issue's code, under its run
        `run` or outside any run, and return the id that updates it."""

    @abstractmethod
    def update_code_step(
        self, issue: IssueReference, step_id: int, step: Mapping[str, object]
    ) -> None:
        """Save how the issue's code step `step_id` ended, or got to."""

    @abstractmethod
    def code_steps(
        self, issue: IssueReference
    ) -> list[tuple[int | None, dict[str, object]]]:
        """The issue's code steps in the order they started, each with the
        number of the run it ran in, or None outside one. No log has them."""

    @abstractmethod
    def plan(self, issue: IssueReference) -> str | None:
        """The issue's plan, or None when none was saved."""

    @abstractmethod
    def save_plan(self, issue: IssueReference, plan: str) -> None:
        """Replace the issue's plan."""

    @abstractmethod
    def set_parent(self, issue: IssueReference, parent: IssueReference) -> None:
        """Record that `issue` is a sub-issue of `parent`."""

    @abstractmethod
    def forget(self, issue: IssueReference) -> None:
        """Delete the log, plan, and code steps of the issue and of its
        sub-issues.

        An issue a lesson names as its source stays as an empty record, and
        so does its parent, so the lesson still names it.
        """

    @abstractmethod
    def summaries(
        self,
        where: SummaryFilter = EVERY_ISSUE,
        sort: SummarySort = "updated",
        descending: bool = True,
        cursor: str | None = None,
        limit: int = 50,
    ) -> SummaryPage:
        """A page of at most `limit` summaries of the issues `where` matches.

        Only issues with a stored log or plan count, and no log is read.
        `cursor`, from the page before, resumes after that page's last row in
        the same order; one of another order raises `ValueError` naming it.
        """

    @abstractmethod
    def count_summaries(
        self,
        counts: Mapping[str, SummaryFilter],
        where: SummaryFilter = EVERY_ISSUE,
    ) -> list[RepositoryCounts]:
        """Per repository with issues `where` matches, by slug, how many of
        them each named filter of `counts` matches; no log is read."""

    @abstractmethod
    def waiting_issues(self) -> list[WaitingIssue]:
        """Every unfinished issue whose log says it waits for a person, by
        number and then repository; no log is read whole."""

    @abstractmethod
    def pull_request_condition(
        self, issue: IssueReference
    ) -> PullRequestCondition | None:
        """What was learned of the issue's current pull request, if anything."""

    @abstractmethod
    def learn_pull_request(
        self,
        issue: IssueReference,
        number: int | None,
        change: Callable[[PullRequestCondition], PullRequestCondition],
    ) -> PullRequestCondition | None:
        """Keep what `change` makes of the condition of the issue's pull request.

        Only an issue whose stored log records pull request `number`, any
        number when None, is changed; for any other this returns None and
        changes nothing. `change` gets the condition kept, empty when none is
        or it was of an earlier pull request; no other change comes between.
        Returns the condition kept.
        """

    @abstractmethod
    def unfinished_pull_requests(self) -> list[RecordedPullRequest]:
        """The pull request of each issue whose log records one but no
        ending, neither merged nor closed, by issue slug and number."""

    @abstractmethod
    def finished_at(self, issue: IssueReference) -> datetime | None:
        """When the issue's log was first saved merged or closed, in UTC.

        None while its log has neither status, even when it had one before.
        """

    @abstractmethod
    def hold(self, issue: IssueReference) -> AbstractContextManager[None]:
        """Hold the issue for this process while the block runs.

        Raises `IssueHeldError` at once when another process holds it. A
        holder that dies, even by `SIGKILL`, releases it, so a dead holder
        never blocks the next one and no lock is ever judged stale. While a
        process holds an issue, no other one upgrades the schema: an upgrade
        waits for every hold to end, and a new hold waits for the upgrade.
        """

    @abstractmethod
    def held(self, issue: IssueReference) -> bool:
        """Whether a process holds the issue right now, as `hold` would refuse."""

    # Repositories.

    @abstractmethod
    def lessons(self, slug: str, kind: LessonKind) -> list[Lesson]:
        """The repository's active lessons of one kind, oldest first."""

    @abstractmethod
    def archived_lessons(self, slug: str, kind: LessonKind) -> list[Lesson]:
        """The lessons a compilation replaced, in the order they were archived."""

    @abstractmethod
    def add_lessons(
        self,
        slug: str,
        kind: LessonKind,
        choose: Callable[[list[Lesson]], Sequence[Lesson]],
    ) -> list[Lesson]:
        """Append the lessons `choose` picks given the active ones; return them.

        No other change to the same lessons comes between the read `choose`
        sees and the append, so concurrent calls never lose each other's. A
        learned lesson's source issue is recorded, as an empty one when the
        store holds nothing of it.
        """

    @abstractmethod
    def add_archived_lessons(
        self,
        slug: str,
        kind: LessonKind,
        choose: Callable[[list[Lesson]], Sequence[Lesson]],
    ) -> list[Lesson]:
        """Archive the lessons `choose` picks given the archived ones; return them.

        They are archived after the others, in the order given, without
        being active first. Like `add_lessons`, the read and the append are
        one step, and a learned lesson's source issue is recorded.
        """

    @abstractmethod
    def compile_lessons(
        self,
        slug: str,
        kind: LessonKind,
        seen: Sequence[Lesson],
        replaced: Sequence[Lesson],
        compiled: Sequence[str],
    ) -> bool:
        """Archive `replaced` and put `compiled` where the first of them was.

        Changes nothing and returns False when the active lessons are no
        longer `seen`, as another call changed them since.
        """

    @abstractmethod
    def lesson_repositories(self) -> list[str]:
        """The slug of every repository with a lesson, active or archived,
        in order."""

    @abstractmethod
    def forget_lessons(self, slug: str) -> int:
        """Delete every lesson of the repository, active and archived.

        Returns how many were deleted. An issue kept only as the source of a
        deleted lesson goes with it, as `forget` would have deleted it.
        """

    @abstractmethod
    def forget_archived_lessons(self, before: datetime) -> int:
        """Delete every repository's lessons archived before `before`.

        Returns how many were deleted, and drops the issues they alone kept,
        as `forget_lessons` does.
        """

    @abstractmethod
    def baseline(self, slug: str) -> str | None:
        """The default-branch tree of the repository whose tests last passed."""

    @abstractmethod
    def save_baseline(self, slug: str, tree: str) -> None:
        """Record the tree whose tests passed."""

    @abstractmethod
    def save_usage(
        self, issue: IssueReference, slug: str, rows: Sequence[UsageRow]
    ) -> None:
        """Set what the issue, which changes the repository `slug`, used in the
        hours of `rows`. Other hours stay, also once the issue is forgotten."""

    @abstractmethod
    def daily_tokens(self, slug: str, day: date) -> int:
        """The tokens issues changing the repository spent on a UTC day."""

    @abstractmethod
    def usage(self, first: date, group: UsageGroup) -> list[UsageTotal]:
        """What issues changing each repository used from the UTC day `first`
        on, added up by `group`: days and hours newest first, others by tokens."""

    # History.

    @abstractmethod
    def add_history(self, rows: Sequence[HistoryRow]) -> None:
        """Keep each row, replacing the one kept for its issue and model.

        The rows outlive `forget`, so `status --history` still reads an
        issue's record after `clean --purge` deleted its log. Raises `ValueError`
        naming the issue and model of a row with a negative count.
        """

    @abstractmethod
    def history(self, slug: str) -> list[HistoryRow]:
        """Every row of the repository's finished issues, by number and model."""

    @abstractmethod
    def project_history(
        self, slug: str, key: HistoryKey, limit: int
    ) -> list[MergedRow]:
        """The repository's newest `limit` merged rows of `key`, by `ended_at`."""

    @abstractmethod
    def owner_history(self, owner: str, key: HistoryKey, limit: int) -> list[MergedRow]:
        """The newest `limit` merged rows of `key` over every repository of
        the owner, by `ended_at`."""

    # The workspace.

    @abstractmethod
    def outages(self) -> list[Outage]:
        """The outages under way, one per model, oldest first."""

    @abstractmethod
    def record_outage(self, outage: Outage) -> None:
        """Record a model's outage, unless one of that model is under way."""

    @abstractmethod
    def end_outage(self, model: str) -> None:
        """Forget the model's outage, if any."""

    @abstractmethod
    def record_messages(self, subject: str, texts: Sequence[str]) -> set[str]:
        """Keep `texts` as the last messages on `subject`, such as an issue's
        URL; return those that were not among the ones before."""

    @abstractmethod
    def record_pass(self, finished_at: datetime) -> None:
        """Keep when the last `work` pass finished. No issue changes."""

    @abstractmethod
    def last_pass(self) -> str | None:
        """When the last `work` pass finished, as ISO 8601 in UTC, if one has."""

    @abstractmethod
    def record_clean(self, started_at: datetime) -> None:
        """Keep when the last clean-up started. No issue changes."""

    @abstractmethod
    def last_clean(self) -> str | None:
        """When the last clean-up started, as ISO 8601 in UTC, if one has."""

    @abstractmethod
    def forget_backups(self, before: datetime | None = None) -> list[str]:
        """Delete the copies of the state taken before its schema changed.

        Only those taken before `before`, or every one when it is None.
        Returns what was deleted, named as people find it, such as a path.
        """

    @abstractmethod
    def optimize(self) -> None:
        """Keep lookups fast as the state grows, as a cleanup does at its end.

        Raises `ValueError` when it fails; the state stays as it was.
        """
