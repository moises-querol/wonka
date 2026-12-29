"""The schema of an issue's log, and the outcomes a run can end with."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Literal, NotRequired, TypedDict

from wonka.config import SettingSource, Severity
from wonka.providers import LoggedSettings, ModelSettings

# Statuses `clean` records once an issue's pull request is over.
FINISHED = ("merged", "closed")
# What reading a log, or a field of the wrong type in it, raises; a reader
# that lists many issues catches these so one bad log stops none of the others.
UNREADABLE = (OSError, ValueError, KeyError, TypeError, AttributeError)
# The outcome of a run that only brought unfinished work up to date with the
# base branch, running no round.
UPDATED = "updated"
# The outcome of such a run that left the branch as it was, because conflicts
# stayed, the tests failed after the update, or an error stopped it.
NOT_UPDATED = "not_updated"
# The outcome of a run stopped at a round boundary because the issues changing
# its repository spent the day's token budget.
BUDGET = "budget"
# The outcome of a run a person stopped with Ctrl+C.
INTERRUPTED = "interrupted"
# The outcome of a run stopped by GitHub, a remote, or a model provider failing
# for now, after its retries: it says nothing about the work.
UNAVAILABLE = "unavailable"
# The outcome of a run the model provider refused because the account ran out:
# it says nothing about the work, and no number of them makes the work wait.
OUT_OF_CREDIT = "out_of_credit"
Usage = dict[str, object]
ToolCall = dict[str, object]
# Lessons for the agents that write the code, or for the review agent.
LessonKind = Literal["implement", "review"]
Status = Literal[
    "new",
    "planned",
    "implementing",
    "testing",
    "reviewing",
    "refactoring",
    "rebasing",
    "publishing",
    "pr_open",
    "failed",
    "merged",
    "closed",
]


class StepTimes(TypedDict):
    """When a timed step started and finished, in the format of a run's times.

    A step that ends with an error or at the step limit still records when it
    finished; a step a call died in keeps its start and no finish.
    """

    started_at: NotRequired[str]
    finished_at: NotRequired[str]


class CodeStep(StepTimes, TypedDict):
    """One process that ran the clone's code: the install, tests, or a tool.

    `image` is the one its container ran. `error` says why a process could not
    run at all; `output_tail` is kept only when it exits with a failure.
    """

    step: str
    command: list[str]
    image: str
    exit_code: int | None
    timed_out: bool
    output_tail: str
    error: NotRequired[str]


class LastStep(StepTimes, TypedDict):
    """Where an issue's last call got to: its phase, or its status at rest.

    `error` says why the call stopped in that phase. No `finished_at` means it
    is still running, or the process died in it.
    """

    step: str
    error: NotRequired[str]


class Criterion(TypedDict):
    criterion: str
    met: bool
    evidence: str


class AgentEntry(StepTimes, TypedDict):
    """What an agent run writes as it goes: its tool calls and token usage.

    `settings` and `max_steps` say what it ran with, and `limit` which limit
    stopped it, if one did. `requests` holds each model request, with the kinds
    of tokens it used and its `seconds`, or `failed` naming the error that ended
    it; `retries` counts requests tried again because the provider failed.
    """

    tool_calls: list[ToolCall]
    usage: Usage
    settings: NotRequired[LoggedSettings]
    max_steps: NotRequired[int]
    limit: NotRequired[Literal["steps", "time"]]
    requests: NotRequired[list[dict[str, object]]]
    retries: NotRequired[int]


class Review(AgentEntry):
    """`reused` says no agent judged these files again: they had passed already."""

    model: str
    passed: bool
    criteria: list[Criterion]
    reused: NotRequired[bool]


class ReviewedWork(TypedDict):
    """The files and plan the latest passed review judged."""

    tree: str
    plan_sha256: str


class Tests(StepTimes, TypedDict):
    exit_code: int | None
    output_tail: str


class Round(AgentEntry):
    """One round of a run; the refactor step has the same fields."""

    round: int | Literal["refactor"]
    input: str
    model: NotRequired[str]
    report: NotRequired[str]
    tests: Tests | None
    review: Review | None


class Refactor(Round):
    outcome: Literal["applied", "reverted", "nothing"] | None


class RebaseStep(AgentEntry):
    """One attempt of the rebase agent at the conflicts of one commit."""

    commit: str
    subject: str
    files: list[str]
    attempt: int
    model: str
    report: str
    resolved: bool


class ModelCall(StepTimes, TypedDict):
    purpose: str
    model: str
    usage: Usage
    settings: NotRequired[LoggedSettings]


class LearnedLesson(TypedDict):
    kind: LessonKind
    lesson: str


class PlannedProfile(TypedDict):
    """What a run is about to apply: the plan's identity, shape, and files.

    `type` and `size` are the plan's `## Category` line, each left out when
    the plan states no legible one. `named` holds every file the plan names
    and `created` those it says it creates.
    """

    plan_sha256: str
    type: NotRequired[str]
    size: NotRequired[str]
    steps: int
    named: list[str]
    created: list[str]
    modules: list[str]
    documentation: bool


class MergedProfile(TypedDict):
    """What a merged pull request changed, read from its files on GitHub.

    `changed` holds every file it touched and `added` those it added.
    """

    changed: list[str]
    added: list[str]
    modules: list[str]
    documentation: bool
    additions: int
    deletions: int


class MeasuredSize(TypedDict):
    """The size a pull request's change measures, at the head commit read."""

    commit: str
    size: str


class QueueRemovalRecord(TypedDict):
    """The merge queue taking out `head` without merging it, for GitHub's `reason`."""

    head: str
    reason: str


class MergeQueueRecord(TypedDict):
    """The pull request's turns in its base branch's merge queue.

    `heads` holds the head commit of each time Wonka queued it, `queued` says
    it waits in the queue now, and `fix` is a removal's reason the next run
    works on. `manual` says a person took it out, so it is theirs to queue.
    """

    queued: bool
    heads: list[str]
    removals: list[QueueRemovalRecord]
    fix: NotRequired[str]
    manual: NotRequired[bool]


class RequestedIssue(TypedDict):
    """An issue an agent asked Wonka to open; `url` once it is open."""

    kind: str
    title: str
    body: str
    url: NotRequired[str]


class SettingRecord(TypedDict):
    value: object
    source: SettingSource


class ToolchainRecord(TypedDict):
    """The image one folder's toolchain ran in during the step, and its source."""

    folder: str
    toolchain: str
    image: str
    source: SettingSource


class SettingsRecord(TypedDict):
    """The settings the last step used, by the key path of `.wonka.yaml`.

    `file` is the repository file read from the default branch, or None, and
    `blob` its git hash. `errors` are why it was not applied, and `notes`
    anything else about it, such as a second file ignored.
    """

    file: str | None
    values: dict[str, SettingRecord]
    blob: NotRequired[str]
    toolchains: NotRequired[list[ToolchainRecord]]
    notes: NotRequired[list[str]]
    errors: NotRequired[list[str]]


class Run(TypedDict):
    run: int
    trigger: str
    started_at: str
    finished_at: str | None
    outcome: str | None
    rounds: list[Round]
    model_calls: list[ModelCall]
    planned: NotRequired[PlannedProfile]
    baseline: NotRequired[StepTimes]
    merge_queue_removal: NotRequired[str]
    refactor: NotRequired[Refactor]
    rebase: NotRequired[list[RebaseStep]]
    # The branch's and the base branch's commits its conflicts were resolved from.
    updated_from: NotRequired[str]
    updated_onto: NotRequired[str]
    ci_failures: NotRequired[list[str]]
    # Jobs GitHub had not started when the run worked on `ci_failures`.
    ci_blocked: NotRequired[list[str]]
    lessons: NotRequired[list[LearnedLesson]]
    tests: NotRequired[Tests]
    error: NotRequired[str]
    failure: NotRequired[str]
    issues: NotRequired[list[RequestedIssue]]


class IssueDetails(TypedDict):
    url: str
    number: int
    title: str


class PullRequestDetails(TypedDict):
    number: int
    url: str


class AddressedComment(TypedDict):
    kind: str
    id: int
    updated_at: str
    action: Literal["addressed", "skipped"]


class Planning(AgentEntry):
    model: str


class HandledCommand(TypedDict):
    """A `/wonka` comment `work` acted on, or answered, once.

    `updated_at` is the revision of the comment `work` read; a later edit is
    answered once, which `edit_answered` records.
    """

    kind: str
    id: int
    command: str
    outcome: Literal["done", "refused"]
    updated_at: str
    edit_answered: NotRequired[bool]


class Waiting(TypedDict):
    """Why the issue waits for a person, as the last `work` run left it.

    `situation` names it as `wonka/work/status.py` does; `phase` and
    `next_step` are the words its status comment shows, and `since` is when
    `work` first left the issue in this situation.
    """

    situation: str
    phase: str
    next_step: str
    since: str


class ReactedComment(TypedDict):
    """A comment mentioning Wonka that it reacted to, so it reacts once."""

    kind: str
    id: int


class PackageRecord(TypedDict):
    """A package a plan's request adds or changes, and its registry's facts.

    `file` is the lock file that holds it, and `earlier` the versions the base
    branch has there, empty for a new package. `named_by` says who asked for
    it: the issue's own text, only the plan, or another package that needs it.
    `needs_build` says only building it tells which packages it needs, so the
    list may lack some and nothing approves it.
    """

    file: str
    ecosystem: str
    name: str
    version: str
    source: str
    hashes: list[str]
    earlier: list[str]
    named_by: Literal["issue", "plan", "package"]
    released: str | None
    from_public_registry: bool | None
    hash_verified: bool | None
    has_wheel: bool | None
    runs_code: bool | None
    withdrawn: bool
    needs_build: bool


class ReportRecord(TypedDict):
    """A report OSV has on a package version, without any of its text."""

    ecosystem: str
    name: str
    version: str
    id: str
    aliases: list[str]
    malware: bool
    severity: Severity | None


class ExemptionRecord(TypedDict):
    """A failed check a person can accept, or did, for one exact package.

    `package` is its `Package.digest`, which covers its source and hashes.
    `check` is a `wonka.dependencies.checks.Check`, and `report` the ID of the
    vulnerability or malware report behind it, None for any other check.
    """

    ecosystem: str
    name: str
    version: str
    package: str
    check: str
    report: str | None


class DecisionRecord(TypedDict):
    """What a `/wonka allow` did, or that Wonka approved a list by itself.

    `by` is the author of the comment whose ID is `comment`, and both are None
    when Wonka approved the list because every check passed. `at` is when the
    comment was written, or when Wonka decided. `packages` is the list it was
    about, as the status comment shows it. `approved` is False for a comment
    that left a check failing and so only recorded its `exemptions`.
    """

    by: str | None
    comment: int | None
    at: str
    approved: bool
    packages: list[str]
    exemptions: list[ExemptionRecord]


class ShownRecord(TypedDict):
    """The list the status comment shows in full, and since when, by GitHub.

    `failed` holds every failed check shown with it, accepted ones included:
    all that a `/wonka allow` can name.
    """

    list: str
    failed: list[ExemptionRecord]
    at: str


class DependencyRecord(TypedDict):
    """The packages a plan's requests resolve to, and how far they have got.

    `requests` identifies the plan's requests. `inputs` and `files` hold the
    SHA-256 of each file of the base branch they were resolved from, None for
    a missing one, and of each file they change. `osv_error` is None once OSV
    answered for every package. `approved` is the place in the log's
    `decisions` of the one that approved the packages, and until there is one
    the issue waits. It also waits while the approval is `suspended`, as OSV
    did not answer before a later install. `written` says the
    branch has the files, and `described` is the SHA-256 of what the pull
    request says of them.
    """

    requests: str
    inputs: dict[str, str | None]
    files: dict[str, str]
    packages: list[PackageRecord]
    reports: list[ReportRecord]
    osv_error: str | None
    approved: NotRequired[int]
    suspended: NotRequired[bool]
    shown: NotRequired[ShownRecord]
    written: NotRequired[bool]
    described: NotRequired[str]


class LogFields(TypedDict, total=False):
    """The top-level state of an issue that a command may change."""

    branch: str | None
    # The branch an issue's `Base:` line named when it was planned; without
    # one, the configured base branch applies.
    base: str
    # The `Base:` lines last reported as edited after the plan, one per line.
    base_reported: str
    status: Status
    updated_at: str
    plan_sha256: str
    # The issue body's hash when it was planned or last amended for, so an
    # edit to the issue reaches the amendment of the plan's criteria.
    issue_sha256: str
    # Criteria the amendment kept though the issue or a trusted comment
    # contradicts them; failing one asks for a new plan, not more work.
    criteria_conflicts: list[str]
    head_commit: str
    ci_reviewed_commit: str
    # The required checks that had not reported on the pull request's head
    # when its checks were last read, which the status comment names.
    checks_not_reported: list[str]
    pull_request: PullRequestDetails
    criteria: list[Criterion]
    reviewed: ReviewedWork
    draft_state: Literal["draft", "ready", "manual"]
    # The state Wonka last asked GitHub for, until GitHub confirms it.
    draft_pending: Literal["draft", "ready"] | None
    squashed: bool
    merge_refused: bool
    merge_queue: MergeQueueRecord
    measured: MeasuredSize
    addressed_comments: list[AddressedComment]
    planning: list[Planning]
    bot_runs: int
    bot_stop: Literal["stopped", "announced"]
    status_comment_id: int
    status_labels: list[str]
    retry_after_run: int
    cancelled: bool
    notice: str
    # Set while the issue waits for a person, None once it goes on.
    waiting: Waiting | None
    commands: list[HandledCommand]
    reacted_mentions: list[ReactedComment]
    merged: MergedProfile
    issue_closed: bool
    history_recorded: bool
    closed_as_done: str
    merged_lessons: list[LearnedLesson]
    fresh_branch: bool
    superseded_work: LogFields
    last_step: LastStep
    candidates: list[str]
    settings: SettingsRecord
    repository_file_reported: str
    dependencies: DependencyRecord
    # Never shortened, so `approved` stays right; exemptions outlast a new plan.
    decisions: list[DecisionRecord]


class Log(LogFields):
    """An issue's whole log, as the store saves and returns it.

    The store's schema revision says which shape it has, so it has no version.

    `repository` is the `<owner>/<repository>` the issue's changes go to.
    `candidates`, when the issue may change several repositories, lists them
    until a run starts; the plan names the one in `repository`.
    """

    repository: str
    issue: IssueDetails
    runs: list[Run]


def new_log(slug: str, issue: IssueDetails, candidates: Sequence[str] = ()) -> Log:
    """Start the log of an issue no command has worked on yet.

    `slug` is the repository its changes go to, the first of `candidates`
    when the issue may change several.
    """
    log: Log = {
        "repository": slug,
        "issue": issue,
        "branch": None,
        "status": "new",
        "runs": [],
    }
    if len(candidates) > 1:
        log["candidates"] = list(candidates)
    return log


def new_model_call(purpose: str, model: ModelSettings) -> ModelCall:
    """Start the log entry of a model call made outside the agents."""
    return {
        "purpose": purpose,
        "model": model.label,
        "settings": model.logged,
        "usage": {},
    }


def handled_commands(log: Log) -> dict[tuple[str, int], HandledCommand]:
    """Return each `/wonka` comment already acted on, by its kind and id."""
    return {(entry["kind"], entry["id"]): entry for entry in log.get("commands", [])}


def has_open_pull_request(log: LogFields) -> bool:
    """Whether the log records the issue's pull request as open."""
    return bool(log.get("pull_request")) and log.get("status") == "pr_open"
