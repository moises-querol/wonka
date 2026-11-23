"""Per-issue workspace folders, their log, and their lock."""

from __future__ import annotations

import json
import logging
import os
from collections import Counter
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Unpack, cast

from wonka.git import IssueReference
from wonka.redact import log_tail
from wonka.workspace.lock import LOCK_FILE, _lock_refusal, _take_flock
from wonka.workspace.log import (
    LOG_VERSION,
    UPDATED,
    CodeStep,
    LastStep,
    Log,
    LogFields,
    PlannedProfile,
    Round,
    Run,
    StepTimes,
)

# The files an issue's folder holds beside its clone and its folders.
PLAN_FILE = "plan.md"
LOG_FILE = "log.json"
REPORT_FILE = "report.md"
# The tokens issues changing one repository spent in each UTC day.
BUDGET_FILE = "budget.json"
# The statuses of an issue no call is working on.
_RESTING_STATUSES = {"new", "planned", "pr_open", "failed", "merged", "closed"}
# The outcomes of a run that ended as it should, with nothing to explain.
_CLEAN_OUTCOMES = {"published", UPDATED}
logger = logging.getLogger(__name__)


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def replace_file(path: Path, text: str) -> None:
    """Replace a file in one step, so readers never see a partial one."""
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(text, encoding="utf-8")
    temporary.replace(path)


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
        replace_file(self.log, json.dumps(log, indent=2) + "\n")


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
