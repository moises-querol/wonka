"""Which of a commit's CI checks count, as `skip_checks` and `required_checks` say."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from fnmatch import fnmatchcase

from wonka.git import Check
from wonka.settings import required_checks, skipped_checks


@dataclass(frozen=True)
class JudgedChecks:
    """The checks of one commit that count.

    `missing` holds the `required_checks` names no check on the commit matches:
    they have not been reported, which is neither a pass nor a failure.
    """

    checks: tuple[Check, ...]
    missing: tuple[str, ...] = ()

    @property
    def failed(self) -> list[Check]:
        return [check for check in self.checks if check.failed]

    @property
    def pending(self) -> list[Check]:
        return [check for check in self.checks if check.pending]

    @property
    def passed(self) -> bool:
        """Whether none is missing and all passed, so true when none counts."""
        return not self.missing and all(check.passed for check in self.checks)


def judged_checks(checks: Iterable[Check]) -> JudgedChecks:
    """Keep the checks that count: the required ones, or else those not skipped."""
    checks = tuple(checks)
    required = required_checks()
    if not required:
        skipped = skipped_checks()
        return JudgedChecks(
            tuple(check for check in checks if not _matches(check, skipped))
        )
    return JudgedChecks(
        tuple(check for check in checks if _matches(check, required)),
        tuple(
            name
            for name in required
            if not any(_matches(check, (name,)) for check in checks)
        ),
    )


def _matches(check: Check, names: tuple[str, ...]) -> bool:
    return any(fnmatchcase(check.name, name) for name in names)
