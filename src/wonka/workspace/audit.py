"""The issue's history of runs rendered for an agent, and the run helpers it uses."""

from __future__ import annotations

import json
from collections.abc import Sequence

from wonka.workspace.log import (
    INTERRUPTED,
    NOT_UPDATED,
    OUT_OF_CREDIT,
    UNAVAILABLE,
    UPDATED,
    Log,
    RebaseStep,
    Review,
    Round,
    Run,
    Tests,
)

MAX_AUDIT_LOG_CHARS = 30_000
# Runs in a row a third party stopped before the work waits for a person: a
# failure wrongly taken as passing must not spend tokens on every call for ever.
_UNAVAILABLE_RUNS = 5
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

    Not `UPDATED`, `NOT_UPDATED`, `INTERRUPTED`, `UNAVAILABLE`, or
    `OUT_OF_CREDIT`.
    """
    passed_over = (UPDATED, NOT_UPDATED, INTERRUPTED, UNAVAILABLE, OUT_OF_CREDIT)
    return [run for run in runs if run["outcome"] not in passed_over]


def stopped_by_outages(runs: Sequence[Run]) -> bool:
    """Whether third parties stopped the last `_UNAVAILABLE_RUNS` runs."""
    latest = runs[-_UNAVAILABLE_RUNS:]
    return len(latest) == _UNAVAILABLE_RUNS and all(
        run["outcome"] == UNAVAILABLE for run in latest
    )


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
