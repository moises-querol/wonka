"""The packages a plan asks for: resolved, checked, approved, then installed.

`settle` runs before any install. It approves packages that pass every check,
if the operator lets it, and stops the call while a person has to decide.
`install` is the one way `apply` installs, so no install skips the lock file
rule or the repeated OSV check.
"""

from __future__ import annotations

import json
import logging
import re
from collections.abc import Sequence, Set
from datetime import UTC, datetime
from pathlib import Path, PurePath
from typing import cast

from wonka import confined, settings
from wonka.dependencies.allow import approve_passing
from wonka.dependencies.checks import Check
from wonka.dependencies.osv import OsvError, can_check, known_reports
from wonka.dependencies.record import (
    approved_packages,
    automatic,
    check,
    facts,
    incomplete,
    refusing,
    report_records,
    same_packages,
    waits,
)
from wonka.dependencies.resolution import Request
from wonka.dependencies.resolver import Outcome, digest, resolve
from wonka.environment import install_dependencies
from wonka.git import Issue, Repository
from wonka.lockfiles.model import Reader, canonical, shown
from wonka.lockfiles.rule import Addition
from wonka.plan.dependencies import requested
from wonka.toolchain import PYTHON, Toolchain
from wonka.workspace.issue import IssueLog, IssueWorkspace
from wonka.workspace.log import (
    DependencyRecord,
    LogFields,
    PackageRecord,
    ReportRecord,
)

logger = logging.getLogger(__name__)
# The resolved files' texts, beside the clone, where no sandbox can write. The
# log holds their digests, and a missing or changed file is resolved again.
_CACHE = "dependencies.json"
_NOT_ASKED = "OSV has not been asked yet."
_CARRIED = ("approved", "suspended", "shown", "written", "described")


class DependencyError(ValueError):
    """A package may not be installed, or no longer."""


class UncheckedError(DependencyError):
    """OSV could not check the approved packages, so nothing was installed."""


def settle(
    workspace: IssueWorkspace,
    repository: Repository,
    log: IssueLog,
    plan: str,
    toolchains: Sequence[Toolchain],
    issue: Issue | None,
) -> bool:
    """Resolve and check what the plan asks for; return whether work may go on.

    It may not while the packages are not approved. A rerun then
    resolves nothing again unless the plan's requests or the base branch's
    files changed, and an approval stands as long as the packages are the same.
    """
    requests = requested(plan, toolchains)
    data = log.data
    waited = waits(data)
    record = data.get("dependencies")
    if requests:
        if (
            record is None
            or (waited and _lacks_facts(record))
            or (waited and _buildable(data, record))
            or not _stands(workspace, repository, record, requests)
        ):
            _renew(workspace, repository, log, requests, toolchains, issue)
    elif record is not None and not record.get("written"):
        data.pop("dependencies")
        log.save()
    record = data.get("dependencies")
    if record is None:
        return True
    rules = settings.dependencies()
    if automatic(data) and rules.new_packages != "auto":
        # The operator has since asked for a person to look first.
        del record["approved"]
        log.save()
    if not waits(data):
        return True
    outage = _ask_osv(log, record)
    if not waits(data):
        return True
    if rules.new_packages == "auto" and approve_passing(
        data, record, rules, datetime.now(UTC), outage
    ):
        if waited:
            # Runs that failed on the packages do not count against the work.
            data["retry_after_run"] = len(data["runs"])
        log.save()
        print("Every check on the packages the plan adds passed, so they are approved.")
        return True
    print(
        "The plan needs packages that are not approved. The issue's status comment "
        "lists them, and says why and how to go on; nothing is installed until then."
    )
    return False


def _requests_key(requests: Sequence[Request]) -> str:
    return digest(
        canonical(
            sorted(
                [item.folder, item.name, item.version, item.development]
                for item in requests
            )
        )
    )


def _stands(
    workspace: IssueWorkspace,
    repository: Repository,
    record: DependencyRecord,
    requests: Sequence[Request],
) -> bool:
    """Whether the recorded result is still what resolving again should give."""
    if record["requests"] != _requests_key(requests):
        return False
    if record.get("written"):
        return True
    base = _base(repository)
    return _cached(workspace, record) is not None and all(
        _digest(base(path)) == known for path, known in record["inputs"].items()
    )


def _lacks_facts(record: DependencyRecord) -> bool:
    """Whether the registry did not answer on a package, so it is asked again."""
    return any(item["hash_verified"] is None for item in record["packages"])


def _base(repository: Repository) -> Reader:
    """Read the files of the base branch, the first commit an install accepts."""
    return repository.approved_files()[0]


def _digest(text: str | None) -> str | None:
    return None if text is None else digest(text)


def _renew(
    workspace: IssueWorkspace,
    repository: Repository,
    log: IssueLog,
    requests: Sequence[Request],
    toolchains: Sequence[Toolchain],
    issue: Issue | None,
) -> None:
    """Resolve the requests and record the result, keeping an approval of the same."""
    logger.info("dependencies: resolving %d requested package(s)", len(requests))
    base = _base(repository)
    with log.step("dependencies"):
        outcome = resolve(base, toolchains, requests, workspace.root)
        record = _record(outcome, requests, issue)
        builds: set[str] = set()
        # Every run starts over without a build, so that each one follows a
        # fresh answer from OSV on the package it builds.
        while incomplete(record):
            _note_reports(record)
            if not (more := _buildable(log.data, record) - builds):
                break
            builds |= more
            outcome = resolve(base, toolchains, requests, workspace.root, builds)
            record = _record(outcome, requests, issue)
    earlier = log.data.get("dependencies")
    # The same packages keep nothing of an approval that covered what they need,
    # now that this is unknown again.
    lost = incomplete(record) and earlier is not None and "approved" in earlier
    if earlier is not None and not lost and same_packages(earlier, record):
        record["reports"] = earlier["reports"]
        record["osv_error"] = earlier["osv_error"]
        kept = {name: value for name, value in earlier.items() if name in _CARRIED}
        cast(dict[str, object], record).update(kept)
    _cache(workspace).write_text(json.dumps(outcome.files), encoding="utf-8")
    log.set(dependencies=record)


def _buildable(data: LogFields, record: DependencyRecord) -> Set[str]:
    """Return the packages to build for the list: nothing they fail is refused.

    So a person accepted the build, and every other failure of the package too.
    """
    results = check(data, record, settings.dependencies(), datetime.now(UTC))
    return {
        result.resolved.package.digest
        for result in results
        if result.resolved.needs_build and not result.failures
    }


def _record(
    outcome: Outcome, requests: Sequence[Request], issue: Issue | None
) -> DependencyRecord:
    return {
        "requests": _requests_key(requests),
        "inputs": outcome.inputs,
        "files": {path: digest(text) for path, text in outcome.files.items()},
        "packages": [
            _package_record(addition, outcome, requests, issue)
            for addition in outcome.additions
        ],
        "reports": [],
        "osv_error": _NOT_ASKED,
    }


def _package_record(
    addition: Addition,
    outcome: Outcome,
    requests: Sequence[Request],
    issue: Issue | None,
) -> PackageRecord:
    item = addition.package
    known = outcome.facts[item]
    asked = any(
        _normal(item.ecosystem, request.name) == _normal(item.ecosystem, item.name)
        for request in requests
    )
    if issue is not None and _names(f"{issue.title}\n{issue.body}", item.name):
        named_by = "issue"
    else:
        named_by = "plan" if asked else "package"
    return {
        "file": addition.file,
        "ecosystem": item.ecosystem,
        "name": item.name,
        "version": item.version,
        "source": item.source,
        "hashes": sorted(item.hashes),
        "earlier": list(addition.earlier),
        "named_by": named_by,
        "released": known.released.isoformat() if known.released else None,
        "from_public_registry": known.from_public_registry,
        "hash_verified": known.hash_verified,
        "has_wheel": known.has_wheel,
        "runs_code": known.runs_code,
        "withdrawn": known.withdrawn,
        "needs_build": known.needs_build,
    }


def _normal(ecosystem: str, name: str) -> str:
    """Return a name as its registry compares it."""
    return re.sub(r"[-_.]+", "-", name).lower() if ecosystem == PYTHON else name


def _names(text: str, name: str) -> bool:
    """Whether a text holds the name by itself, not inside a longer one."""
    pattern = rf"(?<![\w@/.-]){re.escape(name)}(?![\w/-]|\.\w)"
    return re.search(pattern, text, re.IGNORECASE) is not None


def _ask_osv(log: IssueLog, record: DependencyRecord) -> str | None:
    """Update the reports, and return why OSV did not answer, or None if it did.

    An outage keeps the list as a person reads it: the install asks again
    anyway. An answer restores an approval that only an outage suspended.
    """
    error = None
    try:
        record["reports"] = _reports(record)
        record["osv_error"] = None
        record.pop("suspended", None)
    except OsvError as caught:
        error = str(caught)
        if record["osv_error"] is not None:
            record["osv_error"] = error
    log.save()
    return error


def _reports(record: DependencyRecord) -> list[ReportRecord]:
    """Ask OSV about the packages it can look up; the others fail its check."""
    packages = (item.package for item in facts(record))
    return report_records(known_reports(filter(can_check, packages)))


def _cache(workspace: IssueWorkspace) -> Path:
    return workspace.root / _CACHE


def _cached(
    workspace: IssueWorkspace, record: DependencyRecord
) -> dict[str, str] | None:
    """Return the resolved files' texts, or None unless they are the recorded ones."""
    try:
        files = json.loads(_cache(workspace).read_text(encoding="utf-8"))
        found = {path: digest(text) for path, text in files.items()}
    except (OSError, ValueError, AttributeError):
        return None
    return files if found == record["files"] else None


def write(workspace: IssueWorkspace, repository: Repository, log: IssueLog) -> bool:
    """Write the approved manifest and lock files once; return whether it did.

    Files that the branch already changed are never overwritten.
    """
    record = log.data.get("dependencies")
    if record is None or record.get("written"):
        return False
    files = _cached(workspace, record)
    if files is None or waits(log.data):
        raise DependencyError("The approved packages were not resolved.")
    clone = repository.path
    current = {path: confined.read_text(clone, path) for path in files}
    written = current != files
    if written:
        accepted = repository.approved_files()
        for path, text in current.items():
            if text not in [read(path) for read in accepted]:
                raise DependencyError(
                    f"{shown(path)} already differs from the base branch, so the "
                    "approved packages cannot be added to it. Comment `/wonka "
                    "plan <guidance>` to start on a new branch."
                )
        for path, text in files.items():
            _write_file(clone, path, text)
    record["written"] = True
    log.save()
    return written


def _write_file(clone: Path, path: str, text: str) -> None:
    target = clone / PurePath(path)
    confined.check_folder(clone, target.parent)
    if target.is_symlink():
        raise DependencyError(f"{shown(path)} is a link, so it was not written.")
    target.write_text(text, encoding="utf-8", newline="")


def install(
    repository: Repository, toolchains: Sequence[Toolchain], log: IssueLog
) -> None:
    """Install the toolchains' locked packages, if each is still acceptable.

    An install that changes a protected path raises `ProtectedChangeError`.
    """
    if toolchains:
        _recheck(log)
        install_dependencies(
            repository.path,
            toolchains,
            settings.command_timeout(),
            repository.approved_files(),
            approved_packages(log.data),
        )
    repository.check_protected(committed=False)


def _note_reports(record: DependencyRecord) -> None:
    """Keep what OSV now says of the packages, or why it did not answer."""
    try:
        record["reports"] = _reports(record)
        record["osv_error"] = None
    except OsvError as error:
        record["osv_error"] = str(error)


def _recheck(log: IssueLog) -> None:
    """Ask OSV again about the approved packages, when the issue has any.

    Failures a person accepted still pass. Any other takes the approval back
    and raises `DependencyError` naming the package. No answer from OSV only
    suspends the approval, until it answers or a person accepts that too.
    """
    record = log.data.get("dependencies")
    if record is None or "approved" not in record:
        return
    _note_reports(record)
    results = check(log.data, record, settings.dependencies(), datetime.now(UTC))
    refused = refusing(results)
    unanswered = record["osv_error"] is not None and all(
        failure.check is Check.OSV for _, failure in refused
    )
    if refused and unanswered:
        record["suspended"] = True
    elif refused:
        del record["approved"]
        record.pop("suspended", None)
    log.save()
    if refused and unanswered:
        raise UncheckedError(
            "Nothing was installed, since the approved packages could not be "
            f"checked again: {record['osv_error']}"
        )
    if refused:
        listed = [
            f"{shown(version.name)} {shown(version.version)}: {failure.reason}"
            for version, failure in refused
        ]
        raise DependencyError(
            "Nothing was installed, since approved packages are now refused: "
            f"{' '.join(listed)}"
        )
