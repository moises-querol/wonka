"""How the issue and the pull request show the packages a person decides on.

Names, versions, sources, hashes, and report IDs come from registries, OSV, and
a model's plan. Each is shown in a code span that it cannot leave, or after the
check of its form, so none becomes Markdown or an @mention. No description or
advisory text is kept, so none is shown.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import datetime

from wonka.config import DependencySettings
from wonka.dependencies.checks import Check, Checked, Exemption, Failure
from wonka.dependencies.osv import Report
from wonka.dependencies.record import (
    approver,
    blocked,
    check,
    exemptions,
    package,
    refusing_reports,
    reports,
)
from wonka.dependencies.resolver import digest
from wonka.lockfiles.model import Package, PackageVersion
from wonka.plan.sections import DEPENDENCIES
from wonka.workspace.log import DependencyRecord, LogFields, PackageRecord

_REPORT_URL = "https://osv.dev/vulnerability/"
_DATE_CHARS = len("2026-01-31")
# A longer hash, such as one with its file's URL, is shown by its digest.
_MAX_HASH_CHARS = 100
_NAMED_BY = {
    "issue": "the issue",
    "plan": "only the plan",
    "package": "another package",
}
_RUNS_CODE = {True: "yes", False: "no", None: "not known"}
_ALLOW = "/wonka allow"
_REPLAN = "`/wonka plan <guidance>`"
# What in a code span would end it, or its table cell.
_ENDS_CODE = {"`": "\\x60", "|": "\\x7c"}


@dataclass(frozen=True)
class Listing:
    """The packages that wait for approval, as Markdown.

    `approvable` says whether a bare `/wonka allow` approves them now.
    """

    text: str
    approvable: bool


def code(text: str) -> str:
    """Return untrusted text as a code span, two texts never shown the same."""
    escaped = text.encode("unicode_escape").decode("ascii")
    for character, replacement in _ENDS_CODE.items():
        escaped = escaped.replace(character, replacement)
    return f"`{escaped}`" if escaped.strip() else "(empty)"


def label(version: PackageVersion) -> str:
    return f"{code(version.name)} {code(version.version)}"


def hash_shown(item: Package) -> str:
    """Return a package's hash, or one digest that changes when any hash does."""
    hashes = sorted(item.hashes)
    if not hashes:
        return "none"
    if len(hashes) == 1 and len(hashes[0]) <= _MAX_HASH_CHARS:
        return code(hashes[0])
    combined = digest("\n".join(hashes))
    return f"{code(f'sha256:{combined}')} of {len(hashes)} hashes"


def summary(record: PackageRecord) -> str:
    """Name a package, its source, and its hashes, for the log of an approval."""
    item = package(record)
    return (
        f"{item.ecosystem} {item.name} {item.version} in {record['file']} "
        f"from {item.source or 'its registry'}, {hash_shown(item)}"
    )


def _row(record: PackageRecord) -> str:
    item = package(record)
    earlier = ", ".join(map(code, record["earlier"]))
    released = record["released"]
    cells = [
        label(item.package_version),
        code(record["file"]),
        f"update of {earlier}" if earlier else "new",
        released[:_DATE_CHARS] if released else "not known",
        _NAMED_BY[record["named_by"]],
        _RUNS_CODE[record["runs_code"]],
        code(item.source) if item.source else f"the {item.ecosystem} registry",
        hash_shown(item),
    ]
    return f"| {' | '.join(cells)} |"


def _table(packages: Sequence[PackageRecord]) -> str:
    heading = (
        "Package",
        "File",
        "Change",
        "Released",
        "Named by",
        "Runs its own code",
        "Source",
        "Hash",
    )
    return "\n".join(
        [
            f"| {' | '.join(heading)} |",
            f"|{' --- |' * len(heading)}",
            *map(_row, packages),
        ]
    )


def report_link(report_id: str) -> str:
    """Link a report's page; `known_reports` let only plain IDs through."""
    return f"[{code(report_id)}]({_REPORT_URL}{report_id})"


def _report_line(report: Report, exempted: set[Exemption]) -> str:
    kind = "malware" if report.malware else "vulnerability"
    severity = report.severity or "unknown"
    line = (
        f"- {label(report.package)}: {report_link(report.id)}, {kind}, "
        f"{severity} severity"
    )
    if not report.malware and any(
        item.package == report.package and item.report_id in report.ids
        for item in exempted
    ):
        line += ", exempted"
    return line


def failure_lines(results: Iterable[Checked]) -> list[str]:
    """Return each failed check as a list item; OSV failing is one for all."""
    lines: dict[str, None] = {}
    for result in results:
        name = label(result.resolved.package.package_version)
        for failure in result.failures:
            lines[_failure_line(name, failure)] = None
    return list(lines)


def _failure_line(name: str, failure: Failure) -> str:
    if failure.check is Check.OSV:
        # Its message may name a package.
        return f"- Every package, {failure.check}: {code(failure.reason)}"
    if failure.report is not None:
        return f"- {name}, {failure.check}: {report_link(failure.report.id)}"
    return f"- {name}, {failure.check}: {failure.reason}"


def _answer(results: Sequence[Checked]) -> tuple[str, bool]:
    """Say what to comment, and whether a bare `/wonka allow` approves."""
    if any(
        failure.check is Check.MALWARE for item in results for failure in item.failures
    ):
        return (
            "A package is reported as malware, which nobody can exempt. Comment "
            f"{_REPLAN} to have Wonka do without it.",
            False,
        )
    if blocked(results):
        return (
            "A check that nobody can exempt fails, so this list cannot be "
            f"approved now. Comment {_REPLAN} to change it.",
            False,
        )
    refusing = list(dict.fromkeys(report.id for report in refusing_reports(results)))
    if refusing:
        return (
            "To approve exactly this list and exempt the reports that refuse it, "
            f"for these versions and this issue only, comment:\n\n```text\n{_ALLOW} "
            f"{' '.join(refusing)}\n```\n\nOr comment {_REPLAN} to change it.",
            False,
        )
    return (
        f"To approve exactly this list, comment:\n\n```text\n{_ALLOW}\n```\n\n"
        f"Or comment {_REPLAN} to change it.",
        True,
    )


def listing(
    log: LogFields,
    record: DependencyRecord,
    settings: DependencySettings,
    now: datetime,
) -> Listing:
    """Show every package, report, and failed check, and the command to answer with."""
    results = check(log, record, settings, now)
    answer, approvable = _answer(results)
    parts = [
        "**Packages to approve**, which the plan needs and Wonka has not installed:",
        _table(record["packages"]),
    ]
    if known := reports(record):
        exempted = exemptions(log)
        lines = [_report_line(report, exempted) for report in known]
        parts.append("**Known reports:**\n\n" + "\n".join(lines))
    if failed := failure_lines(results):
        parts.append("**Failed checks:**\n\n" + "\n".join(failed))
    parts.append(answer)
    return Listing("\n\n".join(parts), approvable)


def too_long(record: DependencyRecord) -> str:
    """Say that a list that does not fit in a comment cannot be approved."""
    return (
        f"**Packages to approve:** {len(record['packages'])}, too many to show in "
        f"one comment, so nobody can approve them. Comment {_REPLAN} to ask for "
        "fewer."
    )


def pull_request_section(log: LogFields) -> str | None:
    """Return the packages the branch adds, who approved them, and each exemption."""
    record = log.get("dependencies")
    approved = approver(log)
    if record is None or approved is None or not record.get("written"):
        return None
    lines = []
    listed = set()
    for item in record["packages"]:
        version = package(item).package_version
        listed.add(version)
        earlier = ", ".join(map(code, item["earlier"]))
        change = f"updated from {earlier}" if earlier else "added"
        lines.append(
            f"- {label(version)} in {code(item['file'])}: {change}, approved by "
            f"{code(approved.by)} on {approved.at[:_DATE_CHARS]}"
        )
    for allow in log.get("allows", []):
        for exemption in allow["exemptions"]:
            version = PackageVersion(
                exemption["ecosystem"], exemption["name"], exemption["version"]
            )
            if version in listed:
                lines.append(
                    f"- {report_link(exemption['report'])} on {label(version)}: "
                    f"exempted by {code(allow['by'])} on {allow['at'][:_DATE_CHARS]}"
                )
    return f"{DEPENDENCIES}\n\n" + "\n".join(lines)
