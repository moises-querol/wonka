from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from subprocess import CompletedProcess

import pytest
from fake_github import FakeGitHub
from helpers import (
    BRANCH,
    PLAN,
    FakeAgentRuns,
    StoredPlan,
    configure,
    git,
    publish_first,
    read_log,
    verdict,
    writes,
)

from wonka import cli
from wonka.git import Comment, Issue, IssueReference
from wonka.issue_base import base_lines, named_base

BODY = "Please add the feature.\n\nBase: develop\n"
REFERENCE = IssueReference.parse("https://github.com/acme/widgets/issues/42")


@pytest.fixture
def issue(issue: Issue, request: pytest.FixtureRequest) -> Issue:
    """The issue, with a line that names `develop` as its base branch unless
    the test gives another body."""
    return replace(issue, body=getattr(request, "param", BODY))


@pytest.fixture
def develop(
    origin: Path, push_to_origin: Callable[..., None], github: FakeGitHub
) -> None:
    """Give the remote a `develop` branch one commit ahead of the configured `main`."""
    git(origin, "branch", "develop", "main")
    push_to_origin("develop.py", "DEVELOP = 1\n", branch="develop")
    configure('[github]\nbase_branch = "main"\n')
    github.diagnostic_issue = replace(github.diagnostic_issue, body=BODY)


@pytest.fixture
def planned(
    develop: None,
    planned_issue: str,
    agent_runs: FakeAgentRuns,
    suite_results: list[CompletedProcess[str]],
    tmp_path: Path,
) -> StoredPlan:
    def reads_develop(tools: dict) -> str:
        assert tools["read_file"].invoke({"path": "develop.py"}) == "DEVELOP = 1\n"
        return PLAN

    agent_runs.script = [reads_develop]
    assert cli.main(["plan", planned_issue]) == 0
    return StoredPlan(tmp_path / "workspace" / "acme" / "widgets" / "42")


def test_the_base_line_overrides_the_config_for_plan_branch_and_pull_request(
    planned: StoredPlan,
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
    origin: Path,
) -> None:
    assert read_log(planned)["base"] == "develop"

    publish_first(planned, agent_runs)

    assert github.created[0]["base"] == "develop"
    assert git(origin, "log", "--format=%s", f"develop..{BRANCH}") == (
        "feat: add the feature (#42)"
    )
    assert github.replies == []


def test_apply_updates_the_branch_and_reviews_against_the_stored_base(
    planned: StoredPlan,
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
    origin: Path,
    push_to_origin: Callable[..., None],
) -> None:
    publish_first(planned, agent_runs)
    push_to_origin("later.py", "LATER = 1\n", branch="develop")
    push_to_origin("main_only.py", "MAIN = 1\n")
    github.comments = [Comment(1, "conversation", "maintainer", "OWNER", "Go.", "t")]
    agent_runs.script = [writes("feature.py", "VALUE = 2\n"), verdict()]

    assert cli.main(["apply", str(planned)]) == 0

    assert git(origin, "show", f"{BRANCH}:later.py") == "LATER = 1"
    files = git(origin, "ls-tree", "--name-only", BRANCH).splitlines()
    assert "main_only.py" not in files
    assert "Changes against develop:" in agent_runs.requests[1]


def test_an_edited_base_line_keeps_the_recorded_base_and_says_so_once(
    planned: StoredPlan,
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
) -> None:
    github.diagnostic_issue = replace(github.diagnostic_issue, body="Base: main\n")

    publish_first(planned, agent_runs)
    assert cli.main(["apply", str(planned)]) == 0

    assert github.created[0]["base"] == "develop"
    notices = [body for _, body in github.replies if "`Base:` line" in body]
    assert len(notices) == 1
    assert "now names `main`" in notices[0]
    assert "the work stays on `develop`" in notices[0]
    assert read_log(planned)["base"] == "develop"


def test_a_removed_base_line_keeps_the_recorded_base(
    planned: StoredPlan, agent_runs: FakeAgentRuns, github: FakeGitHub
) -> None:
    github.diagnostic_issue = replace(github.diagnostic_issue, body="No line.")

    publish_first(planned, agent_runs)

    assert github.created[0]["base"] == "develop"
    (notice,) = [body for _, body in github.replies if "`Base:` line" in body]
    assert "was removed" in notice


@pytest.mark.parametrize("issue", ["Base: nope\n"], indirect=True)
def test_a_base_line_naming_a_missing_branch_stops_plan_before_any_model(
    develop: None,
    planned_issue: str,
    agent_runs: FakeAgentRuns,
    capsys: pytest.CaptureFixture[str],
) -> None:
    with pytest.raises(SystemExit):
        cli.main(["plan", planned_issue])

    error = capsys.readouterr().err
    assert "issues/42: its Base: line names 'nope'" in error
    assert "has no branch 'nope'" in error
    assert agent_runs.requests == []


@pytest.mark.parametrize("issue", ["Please add the feature."], indirect=True)
def test_no_base_line_plans_on_the_configured_base_and_records_none(
    develop: None,
    planned_issue: str,
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
    tmp_path: Path,
) -> None:
    github.diagnostic_issue = replace(github.diagnostic_issue, body="No line.")
    agent_runs.script = [lambda tools: PLAN]
    assert cli.main(["plan", planned_issue]) == 0
    plan = StoredPlan(tmp_path / "workspace" / "acme" / "widgets" / "42")

    publish_first(plan, agent_runs)

    assert "base" not in read_log(plan)
    assert github.created[0]["base"] == "main"
    assert github.replies == []


def test_base_lines_skip_fenced_examples() -> None:
    body = "Text\n\n```text\nBase: release-2.x\n```\n\nBase: develop\n"

    assert base_lines(body) == ("develop",)
    assert named_base(REFERENCE, body) == "develop"
    assert named_base(REFERENCE, "No line here.") is None


@pytest.mark.parametrize(
    ("body", "message"),
    [
        ("Base: one\nBase: two\n", "name different branches: 'one', 'two'"),
        ("Base: --upload-pack=x\n", "'--upload-pack=x' is not a branch name"),
        ("Base: main..evil\n", "'main..evil' is not a branch name"),
    ],
)
def test_named_base_refuses_lines_that_name_no_single_branch(
    body: str, message: str
) -> None:
    with pytest.raises(ValueError, match=message) as error:
        named_base(REFERENCE, body)

    assert REFERENCE.url in str(error.value)
