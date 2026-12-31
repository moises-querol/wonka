"""The status checks a branch requires, read from GitHub's REST API."""

from __future__ import annotations

import json

import pytest
from fake_github import FakeGh

from wonka.bot import IDENTITY
from wonka.git import GitError, RequiredCheck, UserAccount, github
from wonka.git.github import GitHub

ACCOUNT = UserAccount(IDENTITY)
BRANCH_PATH = "repos/acme/widgets/branches/main"
RULES_PATH = "repos/acme/widgets/rules/branches/main?per_page=100"
CIRCLECI_APP = 18001
TEKTON_APP = 18002
UNPROTECTED = json.dumps({"name": "main", "protected": False})


def _protected(required: dict[str, object]) -> str:
    return json.dumps(
        {
            "name": "main",
            "protected": True,
            "protection": {"enabled": True, "required_status_checks": required},
        }
    )


def _rules(*rules: dict[str, object]) -> str:
    return json.dumps(list(rules))


def test_classic_protection_and_rulesets_both_name_required_checks(
    gh: FakeGh,
) -> None:
    gh.responses = {
        BRANCH_PATH: _protected(
            {
                "enforcement_level": "non_admins",
                "contexts": ["ci/circleci: build", "lint"],
                "checks": [
                    {"context": "ci/circleci: build", "app_id": CIRCLECI_APP},
                    {"context": "lint", "app_id": None},
                ],
            }
        ),
        RULES_PATH: _rules(
            {"type": "deletion", "ruleset_id": 1},
            {
                "type": "required_status_checks",
                "ruleset_id": 2,
                "parameters": {
                    "strict_required_status_checks_policy": False,
                    "required_status_checks": [
                        {"context": "tekton/test", "integration_id": TEKTON_APP},
                        {"context": "lint"},
                    ],
                },
            },
        ),
    }

    required = GitHub(ACCOUNT).required_checks("acme/widgets", "main")

    assert required == (
        RequiredCheck("ci/circleci: build", CIRCLECI_APP),
        RequiredCheck("lint"),
        RequiredCheck("tekton/test", TEKTON_APP),
    )
    assert any("--paginate" in call for call in gh.calls if RULES_PATH in call)


def test_classic_protection_without_check_apps_reads_its_contexts(
    gh: FakeGh,
) -> None:
    gh.responses = {
        BRANCH_PATH: _protected(
            {"enforcement_level": "everyone", "contexts": ["ci/jenkins"]}
        ),
        RULES_PATH: "[]",
    }

    assert GitHub(ACCOUNT).required_checks("acme/widgets", "main") == (
        RequiredCheck("ci/jenkins"),
    )


def test_a_check_required_of_one_app_and_of_any_is_named_once(gh: FakeGh) -> None:
    gh.responses = {
        BRANCH_PATH: _protected(
            {
                "enforcement_level": "everyone",
                "checks": [{"context": "lint", "app_id": None}],
            }
        ),
        RULES_PATH: _rules(
            {
                "type": "required_status_checks",
                "parameters": {
                    "required_status_checks": [
                        {"context": "lint", "integration_id": TEKTON_APP}
                    ]
                },
            }
        ),
    }

    assert GitHub(ACCOUNT).required_checks("acme/widgets", "main") == (
        RequiredCheck("lint", TEKTON_APP),
    )


@pytest.mark.parametrize(
    "branch",
    [
        UNPROTECTED,
        _protected({"enforcement_level": "off", "contexts": ["lint"]}),
    ],
)
def test_a_branch_that_requires_no_check_yields_none(gh: FakeGh, branch: str) -> None:
    gh.responses = {BRANCH_PATH: branch, RULES_PATH: "[]"}

    assert GitHub(ACCOUNT).required_checks("acme/widgets", "main") == ()


@pytest.mark.parametrize("path", [BRANCH_PATH, RULES_PATH])
def test_a_source_github_refuses_to_show_raises(
    monkeypatch: pytest.MonkeyPatch, path: str
) -> None:
    responses = {BRANCH_PATH: UNPROTECTED, RULES_PATH: "[]"}

    def answer(arguments: list[str], **kwargs: object) -> str:
        if path in arguments:
            raise GitError("gh failed: gh: Resource not accessible (HTTP 403)")
        return next(text for key, text in responses.items() if key in arguments)

    monkeypatch.setattr(github, "run", answer)

    with pytest.raises(GitError, match="HTTP 403"):
        GitHub(ACCOUNT).required_checks("acme/widgets", "main")


# What GitHub answers for rules on a private repository its plan gives no
# rulesets, with `gh`'s prefix.
PLAN_REFUSAL = (
    "gh failed: gh: Upgrade to GitHub Pro or make this repository public to "
    "enable this feature. (HTTP 403)"
)


def test_rulesets_the_plan_does_not_offer_require_nothing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    branch = _protected({"enforcement_level": "everyone", "contexts": ["lint"]})

    def answer(arguments: list[str], **kwargs: object) -> str:
        if RULES_PATH in arguments:
            raise GitError(PLAN_REFUSAL)
        return branch

    monkeypatch.setattr(github, "run", answer)

    assert GitHub(ACCOUNT).required_checks("acme/widgets", "main") == (
        RequiredCheck("lint"),
    )


def test_a_check_run_keeps_the_id_of_the_app_that_ran_it(gh: FakeGh) -> None:
    gh.responses = {
        "repos/acme/widgets/commits/abc123/check-runs?per_page=100": json.dumps(
            {
                "check_runs": [
                    {
                        "id": 1,
                        "name": "ci/circleci: build",
                        "status": "completed",
                        "conclusion": "success",
                        "app": {"id": CIRCLECI_APP, "slug": "circleci-checks"},
                    }
                ]
            }
        ),
        "repos/acme/widgets/commits/abc123/statuses?per_page=100": "[]",
    }

    (build,) = GitHub(ACCOUNT).checks("acme/widgets", "abc123")

    assert build.integration_id == CIRCLECI_APP


def test_a_commit_status_says_whether_an_app_posted_it(gh: FakeGh) -> None:
    gh.responses = {
        "repos/acme/widgets/commits/abc123/check-runs?per_page=100": json.dumps(
            {"check_runs": []}
        ),
        "repos/acme/widgets/commits/abc123/statuses?per_page=100": json.dumps(
            [
                {
                    "id": number,
                    "context": context,
                    "state": "success",
                    "creator": creator,
                }
                for number, (context, creator) in enumerate(
                    [
                        ("coverage", {"type": "Bot"}),
                        ("ci/jenkins", {"type": "User"}),
                        ("ci/orphan", None),
                    ],
                    start=1,
                )
            ]
        ),
    }

    checks = GitHub(ACCOUNT).checks("acme/widgets", "abc123")

    assert [check.integration_status for check in checks] == [True, False, False]
