"""One issue's page: its log as typed views, its plan by section, and the raw log.

The views name the log's fields as `wonka.workspace.log` does, and add what
the page shows beside them: each agent's tokens and each timed step's seconds.
`HIDDEN_FIELDS` names the log's fields the page leaves out on purpose; a test
walks the log's types and fails on any other field the page does not show.
Like the rest of the API, reading a page never raises on a bad log or plan: it
says what it could not read and keeps the rest.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Mapping
from datetime import datetime
from typing import Annotated, Any, cast

from pydantic import AfterValidator, BaseModel, model_validator

from wonka.dashboard.api import IssueCard, card_of, restart
from wonka.estimate.history import span_seconds
from wonka.git import GITHUB_COM, GitHubHost, IssueReference
from wonka.plan.document import parse_plan
from wonka.plan.sections import refusal
from wonka.status.summary import summary
from wonka.store import SchemaChangedError, Store
from wonka.workspace.issue import tokens
from wonka.workspace.log import UNREADABLE, Log

# The log's fields the page leaves out, by `<TypedDict>.<key>`, and why.
HIDDEN_FIELDS = {
    "Log.version": "the log's format, which the raw log shows",
    "LogFields.plan_sha256": "a hash that tells plans apart, not what one says",
    "LogFields.issue_sha256": "a hash that tells issue edits apart",
    "ReviewedWork.plan_sha256": "a hash that tells plans apart",
    "PlannedProfile.plan_sha256": "a hash that tells plans apart",
    "LogFields.budget_counted": "the tokens already added to the daily budget",
    "LogFields.status_comment_id": "the id of the status comment Wonka edits",
    "LogFields.reacted_mentions": "comment ids Wonka reacted to, to react once",
    "AddressedComment.id": "a comment's id, to address it once",
    "HandledCommand.id": "a comment's id, to handle it once",
    "SettingsRecord.blob": "the settings file's git hash, to read it once",
    "LogFields.history_recorded": "whether the history rows are written yet",
}


def _time(value: str) -> str:
    """Refuse a time `span_seconds` could not read, naming it."""
    datetime.fromisoformat(value)
    return value


# A time in the log's ISO 8601 format.
Time = Annotated[str, AfterValidator(_time)]


class Tokens(BaseModel):
    """Tokens by kind, as `wonka status` names them."""

    input: int = 0
    cache_read: int = 0
    cache_write: int = 0
    output: int = 0

    @classmethod
    def of(cls, counts: Counter[str]) -> Tokens:
        return cls(
            input=counts["input"],
            cache_read=counts["cache_read"],
            cache_write=counts["cache_creation"],
            output=counts["output"],
        )


class Timed(BaseModel):
    """A step's times, and its seconds once both are known."""

    started_at: Time | None = None
    finished_at: Time | None = None
    seconds: int | None = None

    @model_validator(mode="after")
    def _seconds(self) -> Timed:
        if self.started_at and self.finished_at:
            self.seconds = span_seconds(self.started_at, self.finished_at)
        return self


def _with_tokens(data: Any, counts: Counter[str]) -> Any:
    """`data` with its `tokens` counted, when it is an object at all."""
    if isinstance(data, dict):
        return {**data, "tokens": Tokens.of(counts)}
    return data


class LoggedSettings(BaseModel):
    profile: str | None = None
    effort: str | None = None


class ModelRequest(BaseModel):
    """One model request: its tokens and seconds, or the error that ended it."""

    input: int = 0
    output: int = 0
    cache_read: int = 0
    cache_write: int = 0
    seconds: float | None = None
    failed: str | None = None


class Agent(Timed):
    """What an agent run wrote: its tool calls, requests, limits and tokens."""

    tool_calls: list[dict[str, Any]] = []
    tokens: Tokens = Tokens()
    settings: LoggedSettings | None = None
    max_steps: int | None = None
    limit: str | None = None
    requests: list[ModelRequest] = []
    retries: int | None = None

    @model_validator(mode="before")
    @classmethod
    def _count(cls, data: Any) -> Any:
        usage = data.get("usage") if isinstance(data, dict) else None
        return _with_tokens(data, tokens(usage))


class Criterion(BaseModel):
    criterion: str
    met: bool
    evidence: str


class Review(Agent):
    model: str
    passed: bool
    criteria: list[Criterion] = []
    reused: bool = False


class Tests(Timed):
    exit_code: int | None
    output_tail: str = ""


class Round(Agent):
    round: int | str
    input: str = ""
    model: str | None = None
    report: str | None = None
    tests: Tests | None = None
    review: Review | None = None


class Refactor(Round):
    outcome: str | None = None


class RebaseStep(Agent):
    commit: str
    subject: str
    files: list[str] = []
    attempt: int
    model: str
    report: str = ""
    resolved: bool


class ModelCall(Timed):
    purpose: str
    model: str
    tokens: Tokens = Tokens()
    settings: LoggedSettings | None = None

    @model_validator(mode="before")
    @classmethod
    def _count(cls, data: Any) -> Any:
        usage = data.get("usage") if isinstance(data, dict) else None
        return _with_tokens(data, tokens(usage))


class Lesson(BaseModel):
    kind: str
    lesson: str


class PlannedProfile(BaseModel):
    type: str | None = None
    size: str | None = None
    steps: int
    named: list[str] = []
    created: list[str] = []
    modules: list[str] = []
    documentation: bool


class RequestedIssue(BaseModel):
    kind: str
    title: str
    body: str
    url: str | None = None


class Run(Timed):
    """One run, with every step it took and the tokens all of them used."""

    run: int
    trigger: str | None = None
    outcome: str | None = None
    tokens: Tokens = Tokens()
    rounds: list[Round] = []
    model_calls: list[ModelCall] = []
    planned: PlannedProfile | None = None
    baseline: Timed | None = None
    merge_queue_removal: str | None = None
    refactor: Refactor | None = None
    rebase: list[RebaseStep] = []
    updated_from: str | None = None
    ci_failures: list[str] = []
    lessons: list[Lesson] = []
    tests: Tests | None = None
    error: str | None = None
    failure: str | None = None
    issues: list[RequestedIssue] = []

    @model_validator(mode="before")
    @classmethod
    def _count(cls, data: Any) -> Any:
        return _with_tokens(data, tokens(data))


class PullRequest(BaseModel):
    number: int
    url: str


class ReviewedWork(BaseModel):
    tree: str


class MergeQueueRemoval(BaseModel):
    head: str
    reason: str


class MergeQueue(BaseModel):
    queued: bool
    heads: list[str] = []
    removals: list[MergeQueueRemoval] = []
    fix: str | None = None
    manual: bool = False


class MeasuredSize(BaseModel):
    commit: str
    size: str


class AddressedComment(BaseModel):
    kind: str
    updated_at: str
    action: str


class Planning(Agent):
    model: str


class HandledCommand(BaseModel):
    kind: str
    command: str
    outcome: str


class MergedProfile(BaseModel):
    changed: list[str] = []
    added: list[str] = []
    modules: list[str] = []
    documentation: bool
    additions: int
    deletions: int


class CodeStep(Timed):
    step: str
    command: list[str]
    image: str
    exit_code: int | None
    timed_out: bool
    output_tail: str = ""
    error: str | None = None


class LastStep(Timed):
    step: str
    error: str | None = None


class SettingRecord(BaseModel):
    value: Any
    source: str


class Toolchain(BaseModel):
    folder: str
    toolchain: str
    image: str
    source: str


class Settings(BaseModel):
    file: str | None
    values: dict[str, SettingRecord] = {}
    toolchains: list[Toolchain] = []
    notes: list[str] = []
    errors: list[str] = []


class Waiting(BaseModel):
    situation: str
    phase: str
    next_step: str
    since: str


class Attempt(BaseModel):
    """The issue-level state of the log, or of the work it superseded."""

    status: str | None = None
    updated_at: str | None = None
    branch: str | None = None
    base: str | None = None
    base_reported: str | None = None
    head_commit: str | None = None
    ci_reviewed_commit: str | None = None
    pull_request: PullRequest | None = None
    criteria: list[Criterion] = []
    criteria_conflicts: list[str] = []
    reviewed: ReviewedWork | None = None
    draft_state: str | None = None
    draft_pending: str | None = None
    squashed: bool | None = None
    merge_refused: bool | None = None
    merge_queue: MergeQueue | None = None
    measured: MeasuredSize | None = None
    addressed_comments: list[AddressedComment] = []
    planning: list[Planning] = []
    bot_runs: int | None = None
    bot_stop: str | None = None
    status_labels: list[str] = []
    retry_after_run: int | None = None
    cancelled: bool | None = None
    notice: str | None = None
    waiting: Waiting | None = None
    commands: list[HandledCommand] = []
    merged: MergedProfile | None = None
    issue_closed: bool | None = None
    closed_as_done: str | None = None
    merged_lessons: list[Lesson] = []
    fresh_branch: bool | None = None
    superseded_work: Attempt | None = None
    code_steps: list[CodeStep] = []
    last_step: LastStep | None = None
    candidates: list[str] = []
    settings: Settings | None = None
    repository_file_reported: str | None = None


class IssueDetails(BaseModel):
    url: str
    number: int
    title: str


class IssueLog(Attempt):
    """The whole log: the issue's state, then each of its runs."""

    repository: str
    issue: IssueDetails
    runs: list[Run]


class PlanSection(BaseModel):
    """One `## ` section of the plan, as Markdown text."""

    title: str
    body: str


class Plan(BaseModel):
    """The plan by section; `refusal` says why the planning agent refused."""

    preamble: str
    sections: list[PlanSection]
    refusal: str | None = None


class Totals(BaseModel):
    """Every token the issue used, and Wonka's seconds planning and running."""

    tokens: Tokens
    seconds: int


class IssuePage(BaseModel):
    """An issue's page.

    `card` holds its header and step trace. `log_error` and `plan_error` say
    what could not be read, and the rest is kept. `raw_log` is the log as the
    store returned it, for the page's Raw log tab. `error` stops the page.
    """

    kind: str = "issue"
    slug: str
    number: int
    url: str
    card: IssueCard
    totals: Totals | None = None
    log: IssueLog | None = None
    log_error: str | None = None
    plan: Plan | None = None
    plan_error: str | None = None
    raw_log: dict[str, Any] | None = None
    error: str | None = None


def issue_page(
    store: Store, slug: str, number: int, host: GitHubHost = GITHUB_COM
) -> IssuePage | None:
    """The issue's page, or None when the store does not hold the issue."""
    issue = IssueReference.from_slug(slug, number, host)
    empty = IssueCard(slug=slug, number=number, url=issue.url)
    try:
        if not store.exists() or (slug, number) not in store.issues(slug):
            return None
        log, log_error = _stored_log(store, issue)
        plan, plan_error = _stored_plan(store, issue)
        condition = store.pull_request_condition(issue)
    except SchemaChangedError as error:
        message = restart(error)
        return IssuePage(
            slug=slug, number=number, url=issue.url, card=empty, error=message
        )
    page = read_page(issue, log, plan)
    if log_error is not None:
        page.log_error = log_error
        page.card = IssueCard(slug=slug, number=number, url=issue.url, error=log_error)
    if plan_error is not None:
        page.plan_error = plan_error
    page.card.pull_request_condition = condition
    return page


def _stored_log(
    store: Store, issue: IssueReference
) -> tuple[dict[str, Any] | None, str | None]:
    try:
        return store.log(issue), None
    except UNREADABLE as error:
        return None, f"The log is unreadable: {error}"


def _stored_plan(store: Store, issue: IssueReference) -> tuple[str | None, str | None]:
    try:
        return store.plan(issue), None
    except UNREADABLE as error:
        return None, f"The plan is unreadable: {error}"


def read_page(
    issue: IssueReference, log: Mapping[str, Any] | None, plan: str | None
) -> IssuePage:
    """The page of an issue's log and plan, either of which may be missing."""
    card = card_of(issue, log)
    page = IssuePage(
        slug=issue.slug,
        number=issue.number,
        url=card.url,
        card=card,
        raw_log=None if log is None else dict(log),
        log_error=card.error,
    )
    if log is not None and card.error is None:
        try:
            page.log = IssueLog.model_validate(log)
            page.totals = Totals.model_validate(summary(cast(Log, log)))
        except UNREADABLE as error:
            page.log = None
            page.log_error = f"The log is unreadable: {error}"
    if plan is None:
        page.plan_error = "No plan is stored for this issue."
    else:
        document = parse_plan(plan)
        page.plan = Plan(
            preamble=document.preamble,
            sections=[
                PlanSection(title=section.title, body=section.body)
                for section in document.sections
            ],
            refusal=refusal(plan),
        )
    return page
