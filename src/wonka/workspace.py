"""Per-issue workspace folders, their log, and their lock."""

from __future__ import annotations

import json
import logging
import os
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from wonka.git import IssueReference

LOG_VERSION = 1
MAX_AUDIT_LOG_CHARS = 30_000
_ROUND_FIELDS = ("round", "input", "tool_calls", "report", "tests")
logger = logging.getLogger(__name__)


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def _is_running(process: int) -> bool:
    try:
        os.kill(process, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def _audit_round(entry: dict[str, object]) -> dict[str, object]:
    """Keep what a round did and how it ended; drop token usage."""
    kept = {name: entry.get(name) for name in _ROUND_FIELDS}
    if "outcome" in entry:
        kept["outcome"] = entry["outcome"]
    review = entry.get("review")
    if review:
        kept["review"] = {
            "tool_calls": review.get("tool_calls", []),
            "criteria": review.get("criteria", []),
            "passed": review.get("passed"),
        }
    return kept


def audit_log(log: dict[str, object], max_chars: int = MAX_AUDIT_LOG_CHARS) -> str:
    """Render the issue's history of runs and rounds as JSON for an agent.

    A run's refactor step is listed after its rounds, as round `refactor`.

    The oldest rounds are dropped first when the history is too long; the most
    recent round is always kept.
    """
    rounds = [
        {"run": run["run"], "trigger": run["trigger"], **_audit_round(entry)}
        for run in log.get("runs", [])
        for entry in [*run["rounds"], *filter(None, [run.get("refactor")])]
    ]
    if not rounds:
        return ""
    omitted = 0
    while True:
        history = {"rounds": rounds[omitted:]}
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

    @property
    def repository(self) -> Path:
        return self.root / "repo"

    @property
    def plan(self) -> Path:
        return self.root / "plan.md"

    @property
    def log(self) -> Path:
        return self.root / "log.json"

    @property
    def report(self) -> Path:
        return self.root / "report.md"

    @contextmanager
    def lock(self) -> Iterator[None]:
        """Hold the issue for this process; refuse when another one holds it.

        A lock left behind by a process that no longer runs is taken over.
        """
        self.root.mkdir(parents=True, exist_ok=True)
        path = self.root / "run.lock"
        while True:
            try:
                descriptor = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
                break
            except FileExistsError:
                owner = path.read_text(encoding="utf-8").strip()
                if owner.isdigit() and _is_running(int(owner)):
                    raise ValueError(
                        f"Another wonka process ({owner}) is working on this issue."
                    ) from None
                path.unlink(missing_ok=True)
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            handle.write(str(os.getpid()))
        try:
            yield
        finally:
            path.unlink(missing_ok=True)

    def read_log(self) -> dict[str, object]:
        """Return the issue's log, or an empty one when none was written yet."""
        if not self.log.is_file():
            return {}
        log = json.loads(self.log.read_text(encoding="utf-8"))
        if log.get("version") != LOG_VERSION:
            raise ValueError(
                f"{self.log} has log version {log.get('version')}; "
                f"this Wonka reads version {LOG_VERSION}."
            )
        return log

    def write_log(self, log: dict[str, object]) -> None:
        """Replace the log in one step so readers never see a partial file."""
        log["updated_at"] = _now()
        temporary = self.log.with_suffix(".json.tmp")
        temporary.write_text(json.dumps(log, indent=2) + "\n", encoding="utf-8")
        os.replace(temporary, self.log)


class IssueLog:
    """The issue's log while a command updates it.

    The top level is the current state of the issue; `runs` is the history of
    `implement` calls and their rounds. Every change is written at once, so the
    file always shows how far the work has got.
    """

    def __init__(self, workspace: IssueWorkspace, data: dict[str, object]) -> None:
        self.workspace = workspace
        self.data = data

    @classmethod
    def load(cls, workspace: IssueWorkspace) -> IssueLog:
        data = workspace.read_log()
        if "issue" not in data:
            raise ValueError(
                f"{workspace.root} has no issue log. Create the plan with "
                "`wonka plan <issue-url>` first."
            )
        return cls(workspace, data)

    def save(self) -> None:
        self.workspace.write_log(self.data)

    def set(self, **fields: object) -> None:
        """Change top-level state, such as `status` or `branch`."""
        if "status" in fields:
            logger.debug("status: %s", fields["status"])
        self.data.update(fields)
        self.save()

    def begin_run(self, trigger: str) -> dict[str, object]:
        runs = self.data.setdefault("runs", [])
        run: dict[str, object] = {
            "run": len(runs) + 1,
            "trigger": trigger,
            "started_at": _now(),
            "finished_at": None,
            "outcome": None,
            "rounds": [],
        }
        runs.append(run)
        logger.debug("run %d: started because of %s", run["run"], trigger)
        self.save()
        return run

    def begin_round(self, reason: str) -> dict[str, object]:
        rounds = self.data["runs"][-1]["rounds"]
        entry: dict[str, object] = {
            "round": len(rounds) + 1,
            "input": reason,
            "tool_calls": [],
            "usage": {},
            "tests": None,
            "review": None,
        }
        rounds.append(entry)
        logger.debug("round %d: started because of %s", entry["round"], reason)
        self.set(status="implementing")
        return entry

    def finish_run(self, outcome: str, **fields: object) -> None:
        run = self.data["runs"][-1]
        run["finished_at"] = _now()
        run["outcome"] = outcome
        logger.debug("run %d: finished, outcome %s", run["run"], outcome)
        self.set(**fields)
