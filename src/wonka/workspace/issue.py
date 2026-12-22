"""Per-issue workspace folders and their log."""

from __future__ import annotations

import logging
from collections import Counter
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Unpack, cast

from wonka.git import GitHubHost, IssueReference
from wonka.providers import CACHE_WRITES
from wonka.redact import log_tail
from wonka.store import Store, open_store
from wonka.workspace.log import (
    UPDATED,
    CodeStep,
    LastStep,
    Log,
    LogFields,
    PlannedProfile,
    Round,
    Run,
    Status,
    StepTimes,
)

# The statuses of an issue no call is working on.
RESTING_STATUSES = {"new", "planned", "pr_open", "failed", "merged", "closed"}
# The outcomes of a run that ended as it should, with nothing to explain.
CLEAN_OUTCOMES = {"published", UPDATED}
# Changes that are progress on the issue even in a call that finds no work.
_PROGRESS = ("status", "draft_state")
# What the command's log says when an issue reaches a status.
STATUS_MESSAGES: dict[Status, str] = {
    "new": "Marked the issue as new",
    "planned": "Marked the issue as planned",
    "implementing": "Started implementing the changes",
    "testing": "Started running the tests",
    "reviewing": "Started reviewing the changes",
    "refactoring": "Started refactoring the changes",
    "rebasing": "Started updating the branch with the base branch",
    "publishing": "Started publishing the changes",
    "pr_open": "Marked the issue as having an open pull request",
    "failed": "Marked the issue as failed",
    "merged": "Marked the issue as merged",
    "closed": "Marked the issue as closed without a merge",
}
# How the command's log names a run's `trigger` and a round's `input`.
CAUSES = {
    "plan": "the plan",
    "resume": "earlier work to resume",
    "plan_updated": "the updated plan",
    "pr_comments": "comments on the pull request",
    "ci_failures": "failed CI checks",
    "conflicts": "conflicts with the base branch",
    "merge_queue": "the pull request's removal from the merge queue",
    "test_failures": "failed tests",
    "review_failures": "unmet acceptance criteria",
    "no_change": "a round that changed no file",
    "conflicts_check": "resolved conflicts to check",
    "merge_queue_check": "an update to check after the merge queue's removal",
    "recheck": "a person's push to unfinished work",
}
logger = logging.getLogger(__name__)


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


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
    cache_creation = sum(_number(details, kind) for kind in CACHE_WRITES)
    uncached = _number(value, "input_tokens") - cache_read - cache_creation
    return Counter(
        input=max(uncached, 0),
        cache_read=cache_read,
        cache_creation=cache_creation,
        output=_number(value, "output_tokens"),
    )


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


@dataclass(frozen=True)
class IssueWorkspace:
    """One issue: the folder of its clones, and its state in the store.

    Each issue has its own folder and clone, so several issues of the same
    repository can be worked on at the same time. Its log and plan live in
    the store, never in the folder.
    """

    root: Path
    issue: IssueReference
    store: Store

    @classmethod
    def for_issue(
        cls, base: Path, database: Path, reference: IssueReference
    ) -> IssueWorkspace:
        """The issue's folder in the workspace at `base`, and its state in the
        store of `database`."""
        root = base / reference.owner / reference.repository / str(reference.number)
        return cls(root, reference, open_store(base, database, reference.host))

    @classmethod
    def all(
        cls, base: Path, database: Path, host: GitHubHost
    ) -> Iterator[IssueWorkspace]:
        """Yield every issue the store holds a log or plan of, in repository
        and number order."""
        for slug, number in open_store(base, database, host).issues():
            reference = IssueReference.from_slug(slug, number, host)
            yield cls.for_issue(base, database, reference)

    @classmethod
    def unfinished(
        cls, base: Path, database: Path, host: GitHubHost
    ) -> Iterator[IssueWorkspace]:
        """Yield every issue the store holds a log or plan of that has not
        finished, in the order of `all`, choosing them without reading a log."""
        for slug, number in open_store(base, database, host).unfinished():
            reference = IssueReference.from_slug(slug, number, host)
            yield cls.for_issue(base, database, reference)

    @property
    def slug(self) -> str:
        """The `<owner>/<repository>` of the issue itself."""
        return self.issue.slug

    @property
    def repository(self) -> Path:
        return self.root / "repo"

    @property
    def candidates(self) -> Path:
        """The folder of the clones a plan reads when it may change several."""
        return self.root / "candidates"

    def read_log(self) -> Log | None:
        """Return the issue's log, or None when none was saved yet."""
        data = self.store.log(self.issue)
        return None if data is None else cast(Log, data)

    def write_log(self, log: Log, *, touch: bool = True) -> None:
        """Save the log as a whole, so readers never see part of a change.

        `touch=False` keeps `updated_at`, for a change that is not progress on
        the issue, such as `clean` recording how its pull request ended.
        """
        if touch or "updated_at" not in log:
            log["updated_at"] = _now()
        self.store.save_log(self.issue, log)


class IssueLog:
    """The issue's log while a command updates it.

    The top level is the current state of the issue; `runs` is the history of
    `apply` calls and their rounds. Every change is saved at once, so the
    log always shows how far the work has got.

    `touch` says whether saves move `updated_at`, the last progress on the
    issue. A call that may find nothing to do turns it off until it starts a
    run, so checking an issue is not progress; a change of `status` or of
    the pull request's draft state turns it back on, unless `progress` is
    off: a command that only notices how the pull request ended, such as
    `clean`, makes no progress on the issue.
    """

    def __init__(
        self, workspace: IssueWorkspace, data: Log, *, progress: bool = True
    ) -> None:
        self.workspace = workspace
        self.data = data
        self.progress = progress
        self.touch = progress

    @classmethod
    def load(cls, workspace: IssueWorkspace) -> IssueLog:
        data = workspace.read_log()
        if data is None or "issue" not in data:
            raise ValueError(
                f"{workspace.issue.url} has no issue log. Create the plan with "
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
        self.workspace.write_log(self.data, touch=self.touch)

    def _reach_status(self, status: Status) -> None:
        """Make a new status the last step, unless a step's failure explains it."""
        if "error" not in self.data.get("last_step", {}):
            entry: LastStep = {"step": status, "started_at": _now()}
            if status in RESTING_STATUSES:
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
        """Keep one process that runs the clone's code, timed as `record_times`
        times it, in a row of its own: added as it starts and updated as it
        ends, under the run under way, or under none for the install and the
        baseline that come before a run exists. The log is not saved.
        """
        store, issue = self.workspace.store, self.workspace.issue
        runs = self.data.get("runs", [])
        run = runs[-1]["run"] if runs and runs[-1].get("finished_at") is None else None
        added: list[int] = []

        def save() -> None:
            if added:
                store.update_code_step(issue, added[0], entry)
            else:
                added.append(store.add_code_step(issue, entry, run))

        with record_times(entry, save):
            yield

    def reload(self) -> None:
        """Read the log again after another command of this process wrote it."""
        self.data = IssueLog.load(self.workspace).data

    def set(self, **fields: Unpack[LogFields]) -> None:
        """Change top-level state, such as `status` or `branch`."""
        if "status" in fields:
            logger.info(STATUS_MESSAGES[fields["status"]])
        self._change(**fields)

    def _change(self, **fields: Unpack[LogFields]) -> None:
        if "status" in fields:
            self._reach_status(fields["status"])
        given, current = (
            cast(dict[str, object], fields),
            cast(dict[str, object], self.data),
        )
        if self.progress and any(
            key in given and given[key] != current.get(key) for key in _PROGRESS
        ):
            self.touch = True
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
        logger.info("Started run %d because of %s", run["run"], CAUSES[trigger])
        self.save()
        return run

    def begin_round(self, reason: str, *, by_agent: bool = True) -> Round:
        """Start a round; `by_agent` is false for one that only checks the work."""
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
        logger.info("Started round %d because of %s", entry["round"], CAUSES[reason])
        begin = self.set if by_agent else self._change
        begin(status="implementing")
        return entry

    def finish_run(self, outcome: str, **fields: Unpack[LogFields]) -> None:
        run = self.data["runs"][-1]
        run["finished_at"] = _now()
        run["outcome"] = outcome
        logger.debug("Finished run %d with the outcome %s", run["run"], outcome)
        step = self.data.get("last_step")
        if step is not None and outcome not in CLEAN_OUTCOMES:
            reason = run.get("error") or run.get("failure") or outcome
            step.setdefault("error", log_tail(reason))
            step.setdefault("finished_at", _now())
        self.set(**fields)
