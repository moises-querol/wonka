"""The status checks a branch requires, from branch protection and rulesets."""

from __future__ import annotations

import json
import re

from wonka.git.payloads import JsonObject, app_id, pages
from wonka.git.process import GitError
from wonka.git.records import RequiredCheck

# The ruleset rule that names the status checks a branch requires.
_RULE_TYPE = "required_status_checks"
# Classic protection's enforcement level when it requires no check.
_ENFORCEMENT_OFF = "off"
# GitHub's refusal to show rules on a private repository whose plan offers no
# rulesets, which therefore require nothing.
_PLAN_WITHOUT_RULESETS = re.compile(
    r"Upgrade to GitHub \w+ or make this repository public", re.IGNORECASE
)


def protection_checks(branch: JsonObject) -> tuple[RequiredCheck, ...]:
    """Read the checks classic branch protection requires from a branch.

    `checks` names the app each check must come from; older protection gives
    only `contexts`, which any app or status meets.
    """
    protection = branch.get("protection") or {}
    required = protection.get("required_status_checks") or {}
    if (
        not branch.get("protected")
        or required.get("enforcement_level") == _ENFORCEMENT_OFF
    ):
        return ()
    if checks := required.get("checks"):
        return tuple(
            RequiredCheck(str(check["context"]), app_id(check.get("app_id")))
            for check in checks
        )
    return tuple(
        RequiredCheck(str(context)) for context in required.get("contexts") or []
    )


def ruleset_checks(rules: list[JsonObject]) -> tuple[RequiredCheck, ...]:
    """Read the checks the rulesets active on a branch require."""
    return tuple(
        RequiredCheck(str(check["context"]), app_id(check.get("integration_id")))
        for rule in rules
        if rule.get("type") == _RULE_TYPE
        for check in (rule.get("parameters") or {}).get(_RULE_TYPE) or []
    )


class RequiredChecks:
    """The required check reads of `GitHub`, which supplies `_api`."""

    def _api(self, slug: str, *arguments: str, fields: JsonObject | None = None) -> str:
        raise NotImplementedError

    def required_checks(self, slug: str, branch: str) -> tuple[RequiredCheck, ...]:
        """Read the status checks a branch requires, without repeats.

        A check required both of one App and of any is the App's alone, since
        meeting that one meets both.

        Both sources need only read access: the branch, which carries a
        summary of its classic protection, and the rules active on it, which
        rulesets of the repository and of its organization give. A source
        GitHub refuses to show raises a `GitError`.
        """
        payload = json.loads(self._api(slug, f"repos/{slug}/branches/{branch}"))
        found = dict.fromkeys(
            (*protection_checks(payload), *self._ruleset_checks(slug, branch))
        )
        of_an_app = {
            check.name for check in found if check.required_integration_id is not None
        }
        return tuple(
            check
            for check in found
            if check.required_integration_id is not None or check.name not in of_an_app
        )

    def _ruleset_checks(self, slug: str, branch: str) -> tuple[RequiredCheck, ...]:
        """Read the rulesets' checks; a plan that offers no rulesets requires none."""
        try:
            text = self._api(
                slug, "--paginate", f"repos/{slug}/rules/branches/{branch}?per_page=100"
            )
        except GitError as error:
            if _PLAN_WITHOUT_RULESETS.search(str(error)):
                return ()
            raise
        return ruleset_checks(pages(text))
