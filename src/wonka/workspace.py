"""Per-issue workspace folders, their log, and their lock."""

from __future__ import annotations

import fcntl
import json
import logging
import os
import tempfile
from collections import Counter
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal, NotRequired, TypedDict, Unpack, cast

from wonka.git import IssueReference
from wonka.models import LoggedSettings, ModelSettings
from wonka.redact import log_tail

LOG_VERSION = 1
# Statuses `clean` records once an issue's pull request is over.
FINISHED = ("merged", "closed")
MAX_AUDIT_LOG_CHARS = 30_000
# The outcome of a run that only brought unfinished work up to date with the
# base branch, running no round.
UPDATED = "updated"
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
# The files an issue's folder holds beside its clone and its folders.
PLAN_FILE = "plan.md"
LOG_FILE = "log.json"
REPORT_FILE = "report.md"
LOCK_FILE = "run.lock"
# The tokens issues changing one repository spent in each UTC day.
BUDGET_FILE = "budget.json"
# The folder of the places issues hold under a repository's pull-request limit,
# and the lock that makes counting and reserving them one step.
RESERVATIONS = "reservations"
# The statuses of an issue no call is working on.
_RESTING_STATUSES = {"new", "planned", "pr_open", "failed", "merged", "closed"}
# The outcomes of a run that ended as it should, with nothing to explain.
_CLEAN_OUTCOMES = {"published", UPDATED}
_ROUND_FIELDS = ("round", "input", "tool_calls", "report", "tests")
_REBASE_FIELDS = (
    "commit",
    "subject",
    "files",
    "attempt",
    "tool_calls",
    "report",
    "resolved",
)
logger = logging.getLogger(__name__)
Usage = dict[str, object]
ToolCall = dict[str, object]
# Lessons for the agents that write the code, or for the review agent.
LessonKind = Literal["implement", "review"]


class StepTimes(TypedDict):
    """When a timed step started and finished, in the format of a run's times.

    A step that ends with an error or at the step limit still records when it
    finished; a step a call died in keeps its start and no finish.
    """

    started_at: NotRequired[str]
    finished_at: NotRequired[str]


class CodeStep(StepTimes, TypedDict):
    """One process that ran the clone's code: the install, tests, or a tool.

    `image` is None on the host. `error` says why a process could not run at
    all; `output_tail` is kept only when it exits with a failure.
    """

    step: str
    command: list[str]
    image: str | None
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


class ReadConfirmation(TypedDict):
    """Who replied with a read check's word, and the pull request's head then."""

    by: str
    head: str
    comment: int


class ReadCheck(TypedDict):
    """The word hidden in Wonka's review comments for a person to reply with.

    It belongs to the changes whose stable patch id is `patch_id`, first
    posted on `head`. `comments` are the ids of the review comments posted
    with it, and `comment` the one holding the word, whose text without the
    word is `text`. `answered` holds the replies told the check is still open.
    """

    word: str
    head: str
    patch_id: str
    comments: list[int]
    comment: int
    text: str
    answered: list[int]
    confirmed: NotRequired[ReadConfirmation]


class MeasuredSize(TypedDict):
    """The size a pull request's change measures, at the head commit read."""

    commit: str
    size: str


class RequestedIssue(TypedDict):
    """An issue an agent asked Wonka to open; `url` once it is open."""

    kind: str
    title: str
    body: str
    url: NotRequired[str]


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
    refactor: NotRequired[Refactor]
    rebase: NotRequired[list[RebaseStep]]
    updated_from: NotRequired[str]
    ci_failures: NotRequired[list[str]]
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
    """A `/wonka` comment `work` acted on, or answered, once."""

    kind: str
    id: int
    command: str
    outcome: Literal["done", "refused"]


class LogFields(TypedDict, total=False):
    """The top-level state of an issue that a command may change."""

    branch: str | None
    status: str
    updated_at: str
    plan_sha256: str
    head_commit: str
    ci_reviewed_commit: str
    pull_request: PullRequestDetails
    criteria: list[Criterion]
    reviewed: ReviewedWork
    draft_state: Literal["draft", "ready", "manual"]
    squashed: bool
    merge_refused: bool
    measured: MeasuredSize
    read_check: ReadCheck
    addressed_comments: list[AddressedComment]
    planning: list[Planning]
    bot_runs: int
    bot_stop: Literal["stopped", "announced"]
    budget_counted: int
    status_comment_id: int
    status_labels: list[str]
    retry_after_run: int
    cancelled: bool
    notice: str
    commands: list[HandledCommand]
    merged: MergedProfile
    issue_closed: bool
    closed_as_done: str
    merged_lessons: list[LearnedLesson]
    fresh_branch: bool
    superseded_work: LogFields
    code_steps: list[CodeStep]
    last_step: LastStep
    candidates: list[str]


class Log(LogFields):
    """The whole of `log.json`.

    `repository` is the `<owner>/<repository>` the issue's changes go to.
    `candidates`, when the issue may change several repositories, lists them
    until a run starts; the plan names the one in `repository`.
    """

    version: int
    repository: str
    issue: IssueDetails
    runs: list[Run]


def new_log(slug: str, issue: IssueDetails, candidates: Sequence[str] = ()) -> Log:
    """Start the log of an issue no command has worked on yet.

    `slug` is the repository its changes go to, the first of `candidates`
    when the issue may change several.
    """
    log: Log = {
        "version": LOG_VERSION,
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


def handled_commands(log: Log) -> set[tuple[str, int]]:
    """Return the kind and id of each `/wonka` comment already acted on."""
    return {(entry["kind"], entry["id"]) for entry in log.get("commands", [])}


def has_open_pull_request(log: LogFields) -> bool:
    """Whether the log records the issue's pull request as open."""
    return bool(log.get("pull_request")) and log.get("status") == "pr_open"


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def _today() -> str:
    """The UTC day the shared daily spend is counted for."""
    return datetime.now(UTC).date().isoformat()


def _number(mapping: dict[str, object], key: str) -> int:
    """The integer under `key`, or 0 when it is missing or not a number."""
    value = mapping.get(key)
    return value if isinstance(value, int) else 0


def tokens(value: object) -> Counter[str]:
    """The tokens of every request, by kind: uncached input, cache reads and
    writes, and output.

    LangChain counts cache reads and writes in `input_tokens`, so they are
    taken out of it.
    """
    if isinstance(value, list):
        return sum((tokens(item) for item in value), Counter())
    if not isinstance(value, dict):
        return Counter()
    if "input_tokens" not in value:
        return sum((tokens(item) for item in value.values()), Counter())
    details = value.get("input_token_details")
    details = details if isinstance(details, dict) else {}
    cache_read = _number(details, "cache_read")
    cache_creation = _number(details, "cache_creation")
    uncached = _number(value, "input_tokens") - cache_read - cache_creation
    return Counter(
        input=max(uncached, 0),
        cache_read=cache_read,
        cache_creation=cache_creation,
        output=_number(value, "output_tokens"),
    )


def spent_tokens(value: object) -> int:
    """The tokens a budget counts: every kind, since providers bill them all,
    cache reads included.
    """
    return tokens(value).total()


@contextmanager
def record_times(entry: StepTimes, save: Callable[[], None]) -> Iterator[None]:
    """Record when the block's step starts and finishes in `entry`, saving each.

    A step that raises an `Exception` still records its finish. A call killed
    by any other `BaseException`, such as an interrupt, keeps its start and no
    finish, as a run it killed keeps no `finished_at`.
    """
    entry["started_at"] = _now()
    save()
    try:
        yield
    except Exception:
        entry["finished_at"] = _now()
        save()
        raise
    entry["finished_at"] = _now()
    save()


def _is_running(process: int) -> bool:
    try:
        os.kill(process, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        pass  # It runs, as another user.
    return True


def _running_lock_owner(root: Path) -> int | None:
    """Return the process an issue's lock names, when that process still runs.

    A lock naming no process, an unreadable one, and a missing one name no
    process.
    """
    try:
        owner = (root / LOCK_FILE).read_text(encoding="utf-8").strip()
    except OSError:
        return None
    if not owner.isdigit():
        return None
    process = int(owner)
    return process if _is_running(process) else None


def _take_flock(descriptor: int) -> bool:
    """Take the issue's `flock` on `descriptor`, or say another process holds it."""
    try:
        fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        return False
    return True


def _lock_refusal(root: Path) -> str:
    """How to say another process holds the issue at `root`.

    The holder is the one the kernel refused the lock to, which is not always
    the process the file names: it may not have written its pid yet, or may
    have left a stale one there.
    """
    owner = _running_lock_owner(root)
    if owner is None:
        return "Another wonka process is working on this issue."
    return f"Another wonka process ({owner}) is working on this issue."


def lock_held(root: Path) -> bool:
    """Whether a process holds the issue at `root` right now.

    It asks the kernel for the same `flock` that `lock` takes, so it says
    exactly when `lock` would refuse. A lock left behind by a process that
    died holds nothing, since the kernel released it; the pid the file records
    only names the holder in the refusal message.
    """
    try:
        descriptor = os.open(root / LOCK_FILE, os.O_RDONLY)
    except FileNotFoundError:
        return False
    try:
        return not _take_flock(descriptor)
    finally:
        os.close(descriptor)


def _audit_round(entry: Round, latest_review: bool) -> dict[str, object]:
    """Keep what a round did and how it ended; drop token usage and times.

    Only the latest review keeps every verdict; an earlier one keeps those it
    found unmet, which say what was wrong then.
    """
    kept: dict[str, object] = {name: entry.get(name) for name in _ROUND_FIELDS}
    tests = entry.get("tests")
    if tests:
        kept["tests"] = {
            "exit_code": tests["exit_code"],
            "output_tail": tests["output_tail"],
        }
    if "outcome" in entry:
        kept["outcome"] = entry["outcome"]
    review = entry.get("review")
    if review:
        kept["review"] = {
            "tool_calls": review["tool_calls"],
            "criteria": [
                verdict
                for verdict in review["criteria"]
                if latest_review or not verdict["met"]
            ],
            "passed": review["passed"],
        }
    return kept


def _steps(run: Run) -> list[Round]:
    """A run's rounds, then its refactor step if it has one."""
    return [*run["rounds"], *filter(None, [run.get("refactor")])]


def _audit_rebase(step: RebaseStep) -> dict[str, object]:
    """Keep what a rebase attempt resolved and how; drop token usage."""
    return {
        "round": "rebase",
        **{name: step[name] for name in _REBASE_FIELDS},
    }


def _kept_steps(run: Run) -> list[Round]:
    """A run's steps, latest first, without a refactor that was reverted.

    A reverted refactor's code is gone, so its results say nothing of the head.
    """
    refactor = run.get("refactor")
    reverted = refactor is not None and refactor["outcome"] == "reverted"
    steps = run["rounds"] if reverted else _steps(run)
    return list(reversed(steps))


def last_tests(run: Run) -> Tests | None:
    """Return the tests of a run's latest kept step that ran them."""
    for step in _kept_steps(run):
        if step["tests"] is not None:
            return step["tests"]
    return None


def last_review(run: Run) -> Review | None:
    """Return the review of a run's latest kept step that made one."""
    for step in _kept_steps(run):
        if step["review"] is not None:
            return step["review"]
    return None


def deciding_runs(runs: Sequence[Run]) -> list[Run]:
    """The runs that decided how the work stands.

    Not `UPDATED`, `INTERRUPTED`, `UNAVAILABLE`, or `OUT_OF_CREDIT`.
    """
    passed_over = (UPDATED, INTERRUPTED, UNAVAILABLE, OUT_OF_CREDIT)
    return [run for run in runs if run["outcome"] not in passed_over]


def audit_log(log: Log, max_chars: int = MAX_AUDIT_LOG_CHARS) -> str:
    """Render the issue's history of runs and rounds as JSON for an agent.

    A run's rebase attempts are listed before its rounds, as round `rebase`,
    and its refactor step after them, as round `refactor`.

    The oldest rounds are dropped first when the history is too long; the most
    recent round is always kept.
    """
    reviewed = [
        step for run in log["runs"] for step in _steps(run) if step.get("review")
    ]
    latest_review = reviewed[-1] if reviewed else None
    rounds = [
        {"run": run["run"], "trigger": run["trigger"], **entry}
        for run in log["runs"]
        for entry in [
            *map(_audit_rebase, run.get("rebase", [])),
            *(_audit_round(step, step is latest_review) for step in _steps(run)),
        ]
    ]
    if not rounds:
        return ""
    omitted = 0
    while True:
        history: dict[str, object] = {"rounds": rounds[omitted:]}
        if omitted:
            history = {"earlier_rounds_omitted": omitted, **history}
        text = json.dumps(history, indent=1)
        if len(text) <= max_chars or omitted == len(rounds) - 1:
            return text
        omitted += 1


@dataclass(frozen=True)
class IssueWorkspace:
    """The folder holding one issue's clone, plan, and log.

    Each issue has its own folder and clone, so several issues of the same
    repository can be worked on at the same time.
    """

    root: Path

    @classmethod
    def for_issue(cls, base: Path, reference: IssueReference) -> IssueWorkspace:
        return cls(
            base / reference.owner / reference.repository / str(reference.number)
        )

    @classmethod
    def all(cls, base: Path) -> Iterator[IssueWorkspace]:
        """Yield the direct issue folders below the workspace, in path order.

        Symbolic links are not followed, so an entry cannot lead a caller out
        of the workspace. Repository lessons and unrelated folders are not
        issue workspaces.
        """
        if not base.is_dir() or base.is_symlink():
            return
        folders = [
            path
            for owner in base.iterdir()
            if owner.is_dir() and not owner.is_symlink()
            for repository in owner.iterdir()
            if repository.is_dir()
            and not repository.is_symlink()
            and repository.name != "lessons"
            for path in repository.iterdir()
            if path.name.isdigit() and path.is_dir() and not path.is_symlink()
        ]
        folders.sort(key=lambda path: (*path.parts[:-1], int(path.name)))
        yield from (cls(path) for path in folders)

    @property
    def slug(self) -> str:
        """The `<owner>/<repository>` identity encoded in the folder path."""
        return f"{self.root.parent.parent.name}/{self.root.parent.name}"

    @property
    def repository(self) -> Path:
        return self.root / "repo"

    @property
    def candidates(self) -> Path:
        """The folder of the clones a plan reads when it may change several."""
        return self.root / "candidates"

    @property
    def plan(self) -> Path:
        return self.root / PLAN_FILE

    @property
    def log(self) -> Path:
        return self.root / LOG_FILE

    @property
    def report(self) -> Path:
        return self.root / REPORT_FILE

    def lessons(self, slug: str) -> Path:
        """The folder of lessons shared by every issue that changes `slug`.

        It sits beside the issue folders of that repository, whichever
        repository this issue is in.
        """
        return self.root.parents[2] / slug / "lessons"

    def baseline(self, slug: str) -> Path:
        """The file naming the default-branch tree of `slug` whose tests last passed.

        It is shared by every issue that changes the repository, like the
        lessons.
        """
        return self.root.parents[2] / slug / "baseline"

    def budget(self, slug: str) -> Path:
        """The file of the tokens spent each UTC day by issues changing `slug`.

        It is shared by every issue that changes the repository, like the
        lessons.
        """
        return self.root.parents[2] / slug / BUDGET_FILE

    @contextmanager
    def lock(self) -> Iterator[None]:
        """Hold the issue for this process; refuse when another one holds it.

        The kernel takes the `flock` at once, before any pid is written, and
        releases it when the holder dies, even by `SIGKILL`, so a lock left
        behind by a process that no longer runs does not block the next one.
        The file records the holder's pid, for the refusal message only.
        """
        self.root.mkdir(parents=True, exist_ok=True)
        path = self.root / LOCK_FILE
        descriptor = os.open(path, os.O_CREAT | os.O_WRONLY)
        if not _take_flock(descriptor):
            os.close(descriptor)
            raise ValueError(_lock_refusal(self.root)) from None
        try:
            os.ftruncate(descriptor, 0)
            os.write(descriptor, str(os.getpid()).encode())
            yield
        finally:
            path.unlink(missing_ok=True)
            os.close(descriptor)

    def read_log(self) -> Log | None:
        """Return the issue's log, or None when none was written yet."""
        if not self.log.is_file():
            return None
        log: Log = json.loads(self.log.read_text(encoding="utf-8"))
        if not isinstance(log, dict):
            raise ValueError(f"{self.log} does not contain a JSON object.")
        if log.get("version") != LOG_VERSION:
            raise ValueError(
                f"{self.log} has log version {log.get('version')}; "
                f"this Wonka reads version {LOG_VERSION}."
            )
        return log

    def write_log(self, log: Log, *, touch: bool = True) -> None:
        """Replace the log in one step so readers never see a partial file.

        `touch=False` keeps `updated_at`, for a change that is not progress on
        the issue, such as `clean` recording how its pull request ended.
        """
        if touch or "updated_at" not in log:
            log["updated_at"] = _now()
        temporary = self.log.with_suffix(".json.tmp")
        temporary.write_text(json.dumps(log, indent=2) + "\n", encoding="utf-8")
        temporary.replace(self.log)


def _daily_total(path: Path) -> int:
    """The total a budget file holds for today; a day gone by counts nothing."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return 0
    if not isinstance(data, dict) or data.get("day") != _today():
        return 0
    total = data.get("tokens")
    return total if isinstance(total, int) and not isinstance(total, bool) else 0


def _write_daily_total(path: Path, total: int) -> None:
    """Replace a budget file in one step so readers never see a partial file."""
    temporary = path.with_suffix(".json.tmp")
    temporary.write_text(
        json.dumps({"day": _today(), "tokens": total}, indent=2) + "\n",
        encoding="utf-8",
    )
    temporary.replace(path)


def daily_tokens_spent(workspace: IssueWorkspace, slug: str) -> int:
    """Return the tokens issues changing `slug` spent today, in UTC."""
    return _daily_total(workspace.budget(slug))


def record_daily_tokens(workspace: IssueWorkspace, slug: str, delta: int) -> None:
    """Add `delta` tokens to today's total for issues changing `slug`.

    The read and the write hold a cross-process lock, so spends of concurrent
    `serve` workers all add up.
    """
    path = workspace.budget(slug)
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor = os.open(path.with_suffix(".lock"), os.O_CREAT | os.O_WRONLY)
    try:
        fcntl.flock(descriptor, fcntl.LOCK_EX)
        _write_daily_total(path, _daily_total(path) + delta)
    finally:
        os.close(descriptor)


class Reservation:
    """A place one issue holds under its repository's pull-request limit.

    It counts while its holder keeps the `flock` on its file, so the kernel
    gives it back when the holder dies, even by `SIGKILL`.
    """

    def __init__(self, path: Path, descriptor: int) -> None:
        self.path = path
        self.descriptor = descriptor

    def release(self) -> None:
        """Give the place back."""
        self.path.unlink(missing_ok=True)
        os.close(self.descriptor)


class RepositoryPlaces:
    """The places reserved under one repository's limit, while its lock is held."""

    def __init__(self, folder: Path) -> None:
        self.folder = folder

    def held(self) -> list[str]:
        """The issue URLs of the places held now, one per place.

        A place whose holder died holds no `flock`; it is removed.
        """
        urls = []
        for path in sorted(self.folder.iterdir()):
            try:
                descriptor = os.open(path, os.O_RDONLY)
            except FileNotFoundError:
                continue
            try:
                if _take_flock(descriptor):
                    path.unlink(missing_ok=True)
                else:
                    urls.append(path.read_text(encoding="utf-8"))
            finally:
                os.close(descriptor)
        return urls

    def reserve(self, reference: IssueReference) -> Reservation:
        """Hold a place for the issue until the reservation is released."""
        descriptor, name = tempfile.mkstemp(dir=self.folder)
        fcntl.flock(descriptor, fcntl.LOCK_EX)
        os.write(descriptor, reference.url.encode())
        return Reservation(Path(name), descriptor)


@contextmanager
def repository_places(base: Path, slug: str) -> Iterator[RepositoryPlaces]:
    """Hold the lock on the places of the repository `slug` in the workspace `base`.

    Every thread and process using the workspace takes it, so counting the
    places and reserving one is a single step for all of them.
    """
    folder = base / slug / RESERVATIONS
    folder.mkdir(parents=True, exist_ok=True)
    descriptor = os.open(folder.with_suffix(".lock"), os.O_CREAT | os.O_WRONLY)
    try:
        fcntl.flock(descriptor, fcntl.LOCK_EX)
        yield RepositoryPlaces(folder)
    finally:
        os.close(descriptor)


class IssueLog:
    """The issue's log while a command updates it.

    The top level is the current state of the issue; `runs` is the history of
    `apply` calls and their rounds. Every change is written at once, so the
    file always shows how far the work has got.
    """

    def __init__(self, workspace: IssueWorkspace, data: Log) -> None:
        self.workspace = workspace
        self.data = data

    @classmethod
    def load(cls, workspace: IssueWorkspace) -> IssueLog:
        data = workspace.read_log()
        if data is None or "issue" not in data:
            raise ValueError(
                f"{workspace.root} has no issue log. Create the plan with "
                "`wonka plan <issue-url>` first."
            )
        return cls(workspace, data)

    @property
    def code_slug(self) -> str:
        """The `<owner>/<repository>` the issue's changes go to."""
        return self.data["repository"]

    @property
    def mention(self) -> str:
        """How the issue is named in the repository its changes go to."""
        number = self.data["issue"]["number"]
        own = self.workspace.slug
        return f"#{number}" if own == self.code_slug else f"{own}#{number}"

    def save(self) -> None:
        self.workspace.write_log(self.data)

    def _reach_status(self, status: str) -> None:
        """Make a new status the last step, unless a step's failure explains it."""
        if "error" not in self.data.get("last_step", {}):
            entry: LastStep = {"step": status, "started_at": _now()}
            if status in _RESTING_STATUSES:
                entry["finished_at"] = entry["started_at"]
            self.data["last_step"] = entry

    def start_call(self) -> None:
        """Forget how the previous call ended, once a new one takes over."""
        self.data.pop("last_step", None)

    def settle_last_step(self) -> None:
        """End a call that finished: rest on the status, or keep why it stopped."""
        step = self.data.get("last_step", {})
        status = self.data.get("status", "new")
        if "error" not in step and step.get("step") != status:
            self._reach_status(status)
            self.save()

    @contextmanager
    def step(self, name: str) -> Iterator[None]:
        """Log a phase that has no `status` of its own as the last step."""
        entry: LastStep = {"step": name}
        self.data["last_step"] = entry
        try:
            with record_times(entry, self.save):
                yield
        except Exception as error:
            entry["error"] = log_tail(str(error) or type(error).__name__)
            self.save()
            raise

    @contextmanager
    def code_step(self, entry: CodeStep) -> Iterator[None]:
        """Log one process that runs the clone's code, as `record_times` does.

        Steps are kept at the top level, since the install and the baseline come
        before a run exists.
        """
        self.data.setdefault("code_steps", []).append(entry)
        with record_times(entry, self.save):
            yield

    def reload(self) -> None:
        """Read the log again after another command of this process wrote it."""
        self.data = IssueLog.load(self.workspace).data

    def set(self, **fields: Unpack[LogFields]) -> None:
        """Change top-level state, such as `status` or `branch`."""
        if "status" in fields:
            logger.info("status: %s", fields["status"])
            self._reach_status(fields["status"])
        # Every field of LogFields is a field of Log with the same type.
        self.data.update(cast(Log, fields))
        self.save()

    def begin_run(
        self,
        trigger: str,
        baseline: StepTimes | None = None,
        planned: PlannedProfile | None = None,
    ) -> Run:
        """Start a run; `baseline` holds the times of the tests run before it,
        and `planned` the profile of the plan the run applies.
        """
        runs = self.data["runs"]
        run: Run = {
            "run": len(runs) + 1,
            "trigger": trigger,
            "started_at": _now(),
            "finished_at": None,
            "outcome": None,
            "rounds": [],
            "model_calls": [],
        }
        if baseline is not None:
            run["baseline"] = baseline
        if planned is not None:
            run["planned"] = planned
        runs.append(run)
        logger.info("run %d: started because of %s", run["run"], trigger)
        self.save()
        return run

    def begin_round(self, reason: str) -> Round:
        rounds = self.data["runs"][-1]["rounds"]
        entry: Round = {
            "round": len(rounds) + 1,
            "input": reason,
            "tool_calls": [],
            "usage": {},
            "tests": None,
            "review": None,
        }
        rounds.append(entry)
        logger.info("round %d: started because of %s", entry["round"], reason)
        self.set(status="implementing")
        return entry

    def finish_run(self, outcome: str, **fields: Unpack[LogFields]) -> None:
        run = self.data["runs"][-1]
        run["finished_at"] = _now()
        run["outcome"] = outcome
        logger.debug("run %d: finished, outcome %s", run["run"], outcome)
        step = self.data.get("last_step")
        if step is not None and outcome not in _CLEAN_OUTCOMES:
            reason = run.get("error") or run.get("failure") or outcome
            step.setdefault("error", log_tail(reason))
            step.setdefault("finished_at", _now())
        self.set(**fields)
