"""How the issue and the pull request show new packages, failures, and decisions.

Names, versions, sources, hashes, and report IDs come from registries, OSV, and
a model's plan. Each is shown in a code span that it cannot leave, or after the
check of its form, so none becomes Markdown or an @mention. No description or
advisory text is kept, so none is shown.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime

from wonka.config import DependencySettings
from wonka.dependencies.checks import Check, Checked, Failure
from wonka.dependencies.osv import Report
from wonka.dependencies.record import (
    approval,
    check,
    exempted_version,
    failed,
    incomplete,
    package,
    refusing,
    reports,
)
from wonka.dependencies.resolver import digest
from wonka.lockfiles.model import Package, PackageVersion
from wonka.plan.sections import DEPENDENCIES
from wonka.workspace.log import (
    DependencyRecord,
    ExemptionRecord,
    LogFields,
    PackageRecord,
)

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
# What follows when a person accepts each failed check. Fixed text, as what the
# registries and OSV say of a package is untrusted.
MEANINGS = {
    Check.MALWARE: "the package is reported as malicious, and its code will run in "
    "the sandbox and reach the pull request.",
    Check.HASH: "Wonka cannot tell whether the file it installs later is the one "
    "that was checked.",
    Check.SOURCE: "Wonka cannot vouch for where the package comes from.",
    Check.CODE: "installing it may run code of its own, with a network.",
    Check.BUILD: "its build code runs in the sandbox, with a network, while Wonka is "
    "still working out the list. Nothing is installed yet: Wonka then checks the "
    "packages it needs too, and may ask again.",
    Check.WHEEL: "installing it runs its build code with a network, and that build "
    "may fetch packages that no lock file pins and no check covers.",
    Check.DATE: "Wonka cannot tell how old the version is, so it may be one that "
    "nobody has examined yet.",
    Check.AGE: "the version is so new that a problem in it may not be known yet.",
    Check.WITHDRAWN: "its publisher took the release back, often because it is broken "
    "or unsafe.",
    Check.OSV: "known vulnerabilities and malware reports may have been missed.",
    Check.VULNERABILITY: "the vulnerability comes with the package.",
}
_MALWARE = "**Reported as malware**"
# What in a code span would end it, or its table cell.
_ENDS_CODE = {"`": "\\x60", "|": "\\x7c"}


@dataclass(frozen=True)
class Listing:
    """The packages that wait for approval, as Markdown.

    `approvable` says whether a bare `/wonka allow` approves them now, and
    `failed` holds each failed check it shows, accepted ones included.
    """

    text: str
    approvable: bool
    failed: list[ExemptionRecord]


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


def _report_line(report: Report, accepted: set[str]) -> str:
    kind = "**malware**" if report.malware else "vulnerability"
    severity = report.severity or "unknown"
    line = (
        f"- {label(report.package)}: {report_link(report.id)}, {kind}, "
        f"{severity} severity"
    )
    return f"{line}, accepted" if report.id in accepted else line


def failure_text(results: Sequence[Checked]) -> str:
    """Return every failure nobody accepted, malware first; empty without any."""
    return "\n\n".join(filter(None, (_malware(results), _failed_checks(results))))


def _malware(results: Sequence[Checked]) -> str:
    """Return the packages reported as malware in a block that stands out."""
    lines = [
        f"> {_failure_line(version, failure)}"
        for version, failure in refusing(results)
        if failure.check is Check.MALWARE
    ]
    if not lines:
        return ""
    meaning = f"Accepting it means: {MEANINGS[Check.MALWARE]}"
    return "\n".join(["> [!CAUTION]", f"> {_MALWARE}. {meaning}", ">", *lines])


def _failed_checks(results: Sequence[Checked]) -> str:
    """Return the other failures, each check with what accepting it means."""
    groups: dict[Check, dict[str, None]] = {}
    for version, failure in refusing(results):
        if failure.check is not Check.MALWARE:
            line = f"  {_failure_line(version, failure)}"
            groups.setdefault(failure.check, {})[line] = None
    lines = []
    for failed_check, found in groups.items():
        by_id = failed_check is Check.VULNERABILITY
        name = "Vulnerability" if by_id else code(failed_check.value)
        lines += [f"- {name}. Accepting it means: {MEANINGS[failed_check]}", *found]
    return _headed("**Failed checks:**", lines)


def _headed(heading: str, lines: Sequence[str]) -> str:
    return "\n".join([heading, "", *lines]) if lines else ""


def _failure_line(version: PackageVersion, failure: Failure) -> str:
    if failure.report is not None:
        severity = failure.report.severity or "unknown"
        link = report_link(failure.report.id)
        return f"- {label(version)}: {link}, {severity} severity"
    # OSV's error may name a package.
    reason = code(failure.reason) if failure.check is Check.OSV else failure.reason
    return f"- {label(version)}: {reason}"


def _answer(
    results: Sequence[Checked], settings: DependencySettings, *, partial: bool
) -> str:
    """Say what to comment for the list to be approved, or first completed."""
    failures = [failure for _, failure in refusing(results)]
    names = " ".join(dict.fromkeys(failure.name for failure in failures))
    if partial and not names:
        return (
            "Every failed check is accepted, so at its next run Wonka builds the "
            f"packages that only a build can tell about. Or comment {_REPLAN} to "
            "change the list."
        )
    if names:
        goal = (
            "only to have Wonka build what it must and complete this list"
            if partial
            else "and approve exactly this list"
        )
        text = (
            "To accept every failed check above, for these exact packages and this "
            f"issue only, {goal}, comment:\n\n"
            f"```text\n{_ALLOW} "
            f"{names}\n```\n\nLeave out what you do not accept, and nothing is "
            f"installed. Or comment {_REPLAN} to change the list."
        )
    else:
        text = (
            f"To approve exactly this list, comment:\n\n```text\n{_ALLOW}\n```\n\n"
            f"Or comment {_REPLAN} to change it."
        )
    if any(failure.check is Check.OSV for failure in failures):
        text += " Wonka asks OSV again at its next run."
    elif not failures and settings.new_packages == "auto":
        text += (
            " Or wait: at its next run Wonka asks OSV again, and approves the list "
            "itself if every check still passes."
        )
    return text


def listing(
    log: LogFields,
    record: DependencyRecord,
    settings: DependencySettings,
    now: datetime,
) -> Listing:
    """Show every package, report, and failed check, and the command to answer with."""
    results = check(log, record, settings, now)
    partial = incomplete(record)
    accepted = [
        (result.resolved.package.package_version, failure)
        for result in results
        for failure in result.accepted
    ]
    by_id = {failure.report.id for _, failure in accepted if failure.report}
    known = [_report_line(report, by_id) for report in reports(record)]
    waived = [
        f"- {label(version)}: {code(failure.name)}"
        for version, failure in accepted
        if failure.report is None
    ]
    parts = (
        _malware(results),
        "**Packages to approve**, which the plan needs:",
        _table(record["packages"]),
        _headed("**Known reports:**", known),
        _headed("**Accepted on this issue:**", waived),
        _failed_checks(results),
        _answer(results, settings, partial=partial),
    )
    return Listing(
        "\n\n".join(part for part in parts if part),
        not refusing(results) and not partial,
        failed(results),
    )


def too_long(record: DependencyRecord) -> str:
    """Say that a list that does not fit in a comment cannot be approved."""
    return (
        f"**Packages to approve:** {len(record['packages'])}, too many to show in "
        f"one comment, so nobody can approve them. Comment {_REPLAN} to ask for "
        "fewer."
    )


def pull_request_section(log: LogFields) -> str | None:
    """Return the packages the branch adds, how they were approved, and exemptions."""
    record = log.get("dependencies")
    decision = approval(log)
    if record is None or decision is None or not record.get("written"):
        return None
    listed = {package(item).digest for item in record["packages"]}
    exempted = _exemption_lines(log, listed)
    on = decision["at"][:_DATE_CHARS]
    if decision["by"] is not None:
        approved = f"approved by {code(decision['by'])} on {on}"
    elif exempted:
        approved = (
            f"approved automatically on {on}, as every check passed or a person "
            "had accepted it"
        )
    else:
        approved = f"approved automatically on {on}, as every check passed"
    lines = []
    for item in record["packages"]:
        earlier = ", ".join(map(code, item["earlier"]))
        change = f"updated from {earlier}" if earlier else "added"
        lines.append(
            f"- {label(package(item).package_version)} in {code(item['file'])}: "
            f"{change}, {approved}"
        )
    parts = [DEPENDENCIES, "\n".join(lines)]
    if exempted:
        parts.append("Failed checks a person accepted:\n\n" + "\n".join(exempted))
    return "\n\n".join(parts)


def _exemption_lines(log: LogFields, listed: set[str]) -> list[str]:
    """Say who accepted each failure of the listed packages, the gravest first."""
    found: dict[tuple[str, ...], tuple[int, str]] = {}
    order = [item.value for item in Check]
    for decision in log.get("decisions", []):
        for item in decision["exemptions"]:
            version = exempted_version(item)
            key = (item["package"], item["check"], item["report"] or "")
            if item["package"] in listed and key not in found:
                who = f"{code(decision['by'] or '')} on {decision['at'][:_DATE_CHARS]}"
                line = f"- {_accepted(item)} on {label(version)}: accepted by {who}"
                found[key] = (order.index(item["check"]), line)
    return [line for _, line in sorted(found.values(), key=lambda entry: entry[0])]


def _accepted(item: ExemptionRecord) -> str:
    """Name an accepted failure, so that a reviewer cannot miss the grave ones."""
    if item["report"] is not None:
        link = report_link(item["report"])
        return f"{_MALWARE}, {link}," if item["check"] == Check.MALWARE else link
    name = code(item["check"])
    return f"**No verified hash**, {name}," if item["check"] == Check.HASH else name
