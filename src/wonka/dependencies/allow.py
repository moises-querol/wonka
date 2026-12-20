"""What `/wonka allow` does: approve the list the status comment shows."""

from __future__ import annotations

import re
from datetime import datetime

from wonka.config import DependencySettings
from wonka.dependencies.listing import code, failure_lines, label, summary
from wonka.dependencies.osv import REPORT_ID, Report
from wonka.dependencies.record import blocked, check, list_key, reports, waits
from wonka.git import Comment
from wonka.workspace.log import (
    AllowRecord,
    DependencyRecord,
    ExemptionRecord,
    LogFields,
    ShownRecord,
)

_SEPARATORS = re.compile(r"[\s,]+")


class RefusedError(ValueError):
    """Why a `/wonka allow` was refused, as Markdown for its author."""


def allow(
    log: LogFields,
    comment: Comment,
    words: str,
    settings: DependencySettings,
    now: datetime,
) -> str | None:
    """Approve the waiting packages in the log, and exempt the reports `words` name.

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
    _check_seen(record, comment)
    accepted = _exemptions(record, words)
    entry: AllowRecord = {
        "comment": comment.id,
        "by": comment.author,
        "at": comment.created_at,
        "approved": False,
        "packages": [summary(item) for item in record["packages"]],
        "exemptions": accepted,
    }
    candidate: LogFields = {"allows": [*log.get("allows", []), entry]}
    results = check(candidate, record, settings, now)
    failed = "\n".join(failure_lines(results))
    if failed and not accepted:
        hint = (
            ""
            if blocked(results)
            else "\n\nThe status comment shows the command that exempts them."
        )
        raise RefusedError(
            f"Nothing was approved, since these checks fail:\n\n{failed}{hint}"
        )
    entry["approved"] = not failed
    log["allows"] = candidate["allows"]
    if failed:
        return (
            "Wonka recorded the exemptions, but approved and installed nothing, "
            f"since these checks still fail:\n\n{failed}"
        )
    record["approved"] = comment.id
    return None


def _check_seen(record: DependencyRecord, comment: Comment) -> None:
    """Refuse a comment whose author could not see the list as it is now."""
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


def _written_after(comment: Comment, shown: ShownRecord) -> bool:
    """Compare two of GitHub's times, whose seconds are too coarse for a tie."""
    try:
        written = datetime.fromisoformat(comment.created_at)
        return written > datetime.fromisoformat(shown["at"])
    except (ValueError, TypeError):
        return False


def _exemptions(record: DependencyRecord, words: str) -> list[ExemptionRecord]:
    """Return an exemption for each package version each named report is about."""
    known = reports(record)
    found: list[ExemptionRecord] = []
    for word in dict.fromkeys(filter(None, _SEPARATORS.split(words))):
        if not REPORT_ID.fullmatch(word):
            raise RefusedError(
                f"{code(word)} is not a report ID. Write only report IDs after "
                "`/wonka allow`, or nothing to approve the list as it is."
            )
        named = [report for report in known if word in report.ids]
        if not named:
            raise RefusedError(
                f"No package in the list has a report {code(word)}, so nothing "
                "was approved."
            )
        if malware := next((item for item in named if item.malware), None):
            raise RefusedError(
                f"{code(word)} marks {label(malware.package)} as malware, which "
                "nobody can exempt. Comment `/wonka plan <guidance>` to have "
                "Wonka do without it."
            )
        for exemption in map(_exemption, named):
            if exemption not in found:
                found.append(exemption)
    return found


def _exemption(report: Report) -> ExemptionRecord:
    version = report.package
    return {
        "ecosystem": version.ecosystem,
        "name": version.name,
        "version": version.version,
        "report": report.id,
    }
