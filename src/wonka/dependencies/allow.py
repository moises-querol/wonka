"""What approves a list of packages: `/wonka allow`, or every check passing."""

from __future__ import annotations

import re
from datetime import datetime

from wonka.config import DependencySettings
from wonka.dependencies.checks import Check
from wonka.dependencies.listing import code, failure_text, summary
from wonka.dependencies.record import (
    check,
    incomplete,
    list_key,
    refusing,
    reports,
    waits,
)
from wonka.git import Comment
from wonka.workspace.log import (
    DecisionRecord,
    DependencyRecord,
    ExemptionRecord,
    LogFields,
    ShownRecord,
)

_SEPARATORS = re.compile(r"[\s,]+")
WORDS = tuple(
    item.value for item in Check if item not in (Check.MALWARE, Check.VULNERABILITY)
)


class RefusedError(ValueError):
    """Why a `/wonka allow` was refused, as Markdown for its author."""


def allow(
    log: LogFields,
    comment: Comment,
    words: str,
    settings: DependencySettings,
    now: datetime,
) -> str | None:
    """Approve the waiting packages in the log, accepting the failures `words` name.

    Returns what still refuses the packages when the exemptions are recorded
    but nothing is approved, or None once they are approved. Raises
    `RefusedError`, changing nothing, for a comment that cannot count. The
    caller checked that its author may command Wonka, and saves the log.
    """
    if log.get("cancelled"):
        raise RefusedError(
            "Wonka holds this issue since `/wonka cancel`, so nothing waits for "
            "approval. Comment `/wonka apply` to go on first."
        )
    record = log.get("dependencies")
    if record is None or not waits(log):
        raise RefusedError("No packages wait for approval on this issue.")
    exemptions = _exemptions(record, _shown(record, comment), words)
    decision: DecisionRecord = {
        "by": comment.author,
        "comment": comment.id,
        "at": comment.created_at,
        "approved": False,
        "packages": [summary(item) for item in record["packages"]],
        "exemptions": exemptions,
    }
    candidate: LogFields = {"decisions": [*log.get("decisions", []), decision]}
    failed = failure_text(check(candidate, record, settings, now))
    if failed and not exemptions:
        raise RefusedError(
            f"Nothing was approved, since these checks fail:\n\n{failed}\n\n"
            "The status comment shows the command that accepts them."
        )
    partial = incomplete(record)
    _record(log, record, decision, approved=not failed and not partial)
    if partial and not failed:
        return (
            "Wonka recorded what you accepted, and installed nothing yet. At its "
            "next run it builds the packages that fail "
            f"{code(Check.BUILD.value)} to learn what they need, then checks "
            "the whole list."
        )
    if failed:
        return (
            "Wonka recorded what you accepted, but approved and installed nothing, "
            f"since these checks still fail:\n\n{failed}"
        )
    return None


def approve_passing(
    log: LogFields,
    record: DependencyRecord,
    settings: DependencySettings,
    now: datetime,
    outage: str | None,
) -> bool:
    """Approve the packages without a person, unless any check fails.

    `outage` is why OSV did not answer just now, which fails its check.
    """
    if incomplete(record) or refusing(check(log, record, settings, now, outage)):
        return False
    decision: DecisionRecord = {
        "by": None,
        "comment": None,
        "at": now.isoformat(timespec="seconds"),
        "approved": False,
        "packages": [summary(item) for item in record["packages"]],
        "exemptions": [],
    }
    _record(log, record, decision, approved=True)
    return True


def _record(
    log: LogFields,
    record: DependencyRecord,
    decision: DecisionRecord,
    *,
    approved: bool,
) -> None:
    decision["approved"] = approved
    decisions = log.setdefault("decisions", [])
    decisions.append(decision)
    if approved:
        record["approved"] = len(decisions) - 1
        record.pop("suspended", None)


def _shown(record: DependencyRecord, comment: Comment) -> ShownRecord:
    """Return what the author saw, refusing one who saw another list or none."""
    shown = record.get("shown")
    if shown is None or shown["list"] != list_key(record):
        raise RefusedError(
            "The status comment does not show the current list of packages in "
            "full, so it cannot be approved. Wait for Wonka's next update of it."
        )
    if not _written_after(comment, shown):
        raise RefusedError(
            "The list of packages changed, or was first shown, after this comment "
            "was written. Read it in the status comment and write the command "
            "again as a new comment."
        )
    return shown


def _written_after(comment: Comment, shown: ShownRecord) -> bool:
    """Compare two of GitHub's times, whose seconds are too coarse for a tie."""
    try:
        written = datetime.fromisoformat(comment.created_at)
        return written > datetime.fromisoformat(shown["at"])
    except (ValueError, TypeError):
        return False


def _exemptions(
    record: DependencyRecord, shown: ShownRecord, words: str
) -> list[ExemptionRecord]:
    """Return every failure the author saw that `words` name."""
    ids = {report.id: report.ids for report in reports(record)}
    found: list[ExemptionRecord] = []
    for word in dict.fromkeys(filter(None, _SEPARATORS.split(words))):
        named = [
            item
            for item in shown["failed"]
            if word in (ids[item["report"]] if item["report"] else {item["check"]})
        ]
        if not named:
            raise RefusedError(
                f"{code(word)} names no failed check or report that the list shows, "
                "so nothing was approved. After `/wonka allow` write only the IDs "
                f"of reports and the words for checks, {', '.join(map(code, WORDS))}, "
                "or nothing to approve a list with no failed check."
            )
        found += [item for item in named if item not in found]
    return found
