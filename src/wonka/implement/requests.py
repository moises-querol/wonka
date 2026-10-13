"""Text sent to the implementation and review agents."""

from __future__ import annotations

import json
from collections.abc import Sequence

from wonka.git import Comment

MAX_AUDIT_LOG_CHARS = 30_000
_REASONS = {
    "plan": "Implement the plan below in the repository.",
    "resume": (
        "Earlier work on this plan did not finish. Continue from the "
        "repository's current state; do not start over. The audit log shows "
        "what was done and what still failed."
    ),
    "plan_updated": (
        "The plan changed after the work already in the repository. Bring the "
        "repository in line with the plan below."
    ),
    "pr_comments": (
        "The plan is implemented and its pull request is in review. Address the "
        "review comments below and change nothing else."
    ),
    "test_failures": (
        "The full test suite fails after the previous round. Fix the failures; "
        "their output is in the last round of the audit log."
    ),
    "review_failures": (
        "The review of the previous round found acceptance criteria unmet. "
        "Complete them; the verdicts are in the last round of the audit log."
    ),
}
_ROUND_FIELDS = ("round", "input", "tool_calls", "report", "tests")


def comments_text(comments: Sequence[Comment]) -> str:
    """Render review comments with their author and, when known, their place."""
    pieces: list[str] = []
    for comment in comments:
        place = ""
        if comment.path:
            line = f":{comment.line}" if comment.line else ""
            place = f" on {comment.path}{line}"
        pieces.append(f"Comment by {comment.author}{place}:\n{comment.body}")
    return "\n\n".join(pieces)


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


def _with_audit_log(pieces: list[str], history: str) -> str:
    if history:
        pieces.append(f"Audit log of the work so far:\n{history}")
    return "\n\n".join(pieces)


def implementation_request(
    *,
    reason: str,
    plan: str,
    comments: Sequence[Comment],
    changed_files: Sequence[str],
    history: str,
) -> str:
    """Describe one round of work: why it runs, the plan, and what happened."""
    pieces = [_REASONS[reason], f"Implementation plan:\n{plan}"]
    if comments:
        pieces.append(f"Review comments to address:\n{comments_text(comments)}")
    if changed_files:
        listing = "\n".join(f"- {name}" for name in changed_files)
        pieces.append(f"Files already changed against the default branch:\n{listing}")
    return _with_audit_log(pieces, history)


def refactor_request(plan: str, changed_files: Sequence[str], history: str) -> str:
    listing = "\n".join(f"- {name}" for name in changed_files)
    pieces = [
        f"Files this branch changed:\n{listing}",
        f"Implementation plan the code carries out:\n{plan}",
    ]
    return _with_audit_log(pieces, history)


def review_request(plan: str, diff: str, history: str) -> str:
    pieces = [
        f"Implementation plan:\n{plan}",
        f"Changes against the default branch:\n{diff}",
    ]
    return _with_audit_log(pieces, history)
