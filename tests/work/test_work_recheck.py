"""A person's push to work that stopped unfinished is judged again."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from subprocess import CompletedProcess

import pytest
from fake_github import FakeGitHub
from helpers import (
    PLAN,
    FakeAgentRuns,
    StoredPlan,
    config_file,
    configure,
    git,
    read_log,
    verdict,
    writes,
)
from langchain_core.tools import BaseTool

from wonka import cli
from wonka.apply.review import STANDING_CRITERIA
from wonka.git import Pusher

FEATURE = "The feature works"
OPENAPI = "The OpenAPI schema lists the endpoint"
DOCS = "Docs are updated"
PERSON = Pusher("alice", bot=False)


def _review(unmet: tuple[str, ...]) -> Callable[[dict[str, BaseTool]], str]:
    """A review that finds the plan's criteria met but those in `unmet`."""

    def step(tools: dict[str, BaseTool]) -> str:
        for criterion in (FEATURE, OPENAPI, DOCS):
            tools["record_criterion"].invoke(
                {
                    "criterion": criterion,
                    "met": criterion not in unmet,
                    "evidence": "checked",
                }
            )
        for standing in STANDING_CRITERIA:
            tools["record_criterion"].invoke(
                {"criterion": standing, "met": True, "evidence": "none"}
            )
        return "Reviewed."

    return step


@pytest.fixture
def unfinished(
    labelled: StoredPlan,
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
    capsys: pytest.CaptureFixture[str],
) -> StoredPlan:
    """Work published as a draft with both criteria unmet, then waiting."""
    configure("[apply]\nmax_rounds = 1\n")
    both = _review((OPENAPI, DOCS))
    agent_runs.script = [
        lambda tools: PLAN,
        writes("feature.py"),
        both,
        writes("feature.py", "VALUE = 2\n"),
        both,
    ]
    assert cli.main(["work", "acme/widgets"]) == 1
    assert cli.main(["work", "acme/widgets"]) == 1
    assert read_log(labelled)["runs"][-1]["outcome"] == "stalled"
    agent_runs.forget()
    capsys.readouterr()
    return labelled


def _push(
    issue: StoredPlan,
    github: FakeGitHub,
    origin: Path,
    push_to_origin: Callable[..., None],
    pusher: Pusher = PERSON,
) -> str:
    """Push a commit to the work's branch as `pusher`; return the commit."""
    branch = read_log(issue)["branch"]
    push_to_origin("docs.md", "# Docs\n", branch)
    head = git(origin, "rev-parse", branch).strip()
    assert github.pull_request is not None
    github.pull_request = replace(github.pull_request, head_commit=head)
    github.pushers[head] = pusher
    return head


def _notice(github: FakeGitHub) -> str:
    body = github.bodies[7]
    start = body.index("<!-- wonka:unfinished -->")
    return body[start : body.index("<!-- /wonka:unfinished -->", start)]


def test_the_first_notice_names_the_commit_it_judged(
    unfinished: StoredPlan, github: FakeGitHub
) -> None:
    (created,) = github.created
    head = read_log(unfinished)["head_commit"]

    assert f"Judged at commit {head}." in created["body"]
    assert f"- {OPENAPI}\n- {DOCS}" in created["body"]


def test_a_trusted_persons_push_that_meets_every_criterion_leaves_draft(
    unfinished: StoredPlan,
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
    origin: Path,
    push_to_origin: Callable[..., None],
) -> None:
    github.associations["alice"] = "COLLABORATOR"
    head = _push(unfinished, github, origin, push_to_origin)
    agent_runs.script = [_review(())]

    assert cli.main(["work", "acme/widgets"]) == 0

    # The review alone ran: no agent implemented anything.
    assert len(agent_runs.requests) == 1
    assert git(origin, "rev-parse", read_log(unfinished)["branch"]).strip() == head
    notice = _notice(github)
    assert "**Finished.**" in notice
    assert f"every acceptance criterion is now met at commit {head}" in notice
    assert "Unfinished" not in notice
    run = read_log(unfinished)["runs"][-1]
    assert (run["trigger"], run["outcome"]) == ("recheck", "published")
    assert [entry["input"] for entry in run["rounds"]] == ["recheck"]
    assert read_log(unfinished)["head_commit"] == head
    assert github.pull_request is not None
    assert github.pull_request.draft is False


def test_a_push_that_leaves_a_criterion_unmet_lists_only_that_one(
    unfinished: StoredPlan,
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
    origin: Path,
    push_to_origin: Callable[..., None],
) -> None:
    github.associations["alice"] = "MEMBER"
    head = _push(unfinished, github, origin, push_to_origin)
    agent_runs.script = [_review((DOCS,))]

    assert cli.main(["work", "acme/widgets"]) == 1

    assert len(agent_runs.requests) == 1
    notice = _notice(github)
    assert f"Judged at commit {head}." in notice
    assert f"- {DOCS}" in notice
    assert OPENAPI not in notice
    run = read_log(unfinished)["runs"][-1]
    assert (run["trigger"], run["outcome"]) == ("recheck", "stalled")
    assert github.pull_request is not None
    assert github.pull_request.draft is True
    agent_runs.forget()

    # The same head is judged once.
    assert cli.main(["work", "acme/widgets"]) == 0

    assert agent_runs.requests == []
    assert read_log(unfinished)["runs"][-1]["run"] == run["run"]


def test_wonkas_own_push_is_not_judged_again(
    unfinished: StoredPlan,
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert github.pull_request is not None
    head = read_log(unfinished)["head_commit"]
    github.pull_request = replace(github.pull_request, head_commit=head)

    assert cli.main(["work", "acme/widgets"]) == 0

    assert agent_runs.requests == []
    assert github.pusher_lookups == []
    assert read_log(unfinished)["runs"][-1]["trigger"] == "resume"
    assert "or pushes to its branch" in capsys.readouterr().out


@pytest.mark.parametrize(
    ("pusher", "association", "reason"),
    [
        (Pusher("wonka-app[bot]", bot=True), "NONE", "not a person"),
        (PERSON, "NONE", "who is not trusted"),
    ],
)
def test_a_bots_or_an_untrusted_accounts_push_is_not_judged(
    unfinished: StoredPlan,
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
    origin: Path,
    push_to_origin: Callable[..., None],
    capsys: pytest.CaptureFixture[str],
    pusher: Pusher,
    association: str,
    reason: str,
) -> None:
    github.associations[pusher.login] = association
    head = _push(unfinished, github, origin, push_to_origin, pusher)

    assert cli.main(["work", "acme/widgets"]) == 0

    assert agent_runs.requests == []
    assert github.pusher_lookups == [head]
    assert read_log(unfinished)["runs"][-1]["trigger"] == "resume"
    assert f"Not judging commit {head}: {pusher.login} pushed it, {reason}." in (
        capsys.readouterr().out
    )


def test_a_login_trusted_by_name_is_judged(
    unfinished: StoredPlan,
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
    origin: Path,
    push_to_origin: Callable[..., None],
    suite_results: list[CompletedProcess[str]],
) -> None:
    config = config_file()
    config.write_text(
        config.read_text().replace(
            "[github]\n",
            '[github]\ntrusted_associations = ["OWNER"]\ntrusted_logins = ["Alice"]\n',
        )
    )
    _push(unfinished, github, origin, push_to_origin)
    agent_runs.script = [verdict()]

    assert cli.main(["work", "acme/widgets"]) == 0

    assert read_log(unfinished)["runs"][-1]["trigger"] == "recheck"
