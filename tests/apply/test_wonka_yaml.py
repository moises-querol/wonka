from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from subprocess import CompletedProcess

from fake_github import FakeGitHub
from helpers import (
    PLAN,
    FakeAgentRuns,
    StoredPlan,
    git,
    publish_first,
    read_log,
    writes,
)

from wonka import cli
from wonka.git import Comment

DEVELOP = "version: 1\npull_requests:\n  base_branch: develop\n  draft: never\n"


def test_a_step_runs_with_the_default_branchs_file(
    planned_issue: str,
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
    origin: Path,
    suite_results: list[CompletedProcess[str]],
    push_to_origin: Callable[..., None],
    tmp_path: Path,
) -> None:
    git(origin, "branch", "develop", "main")
    push_to_origin("develop.py", "DEVELOP = 1\n", branch="develop")
    push_to_origin(".wonka.yaml", DEVELOP)

    def reads_develop(tools: dict) -> str:
        assert tools["read_file"].invoke({"path": "develop.py"}) == "DEVELOP = 1\n"
        return PLAN

    agent_runs.script = [reads_develop]
    assert cli.main(["plan", planned_issue]) == 0
    plan = StoredPlan(tmp_path / "workspace" / "acme" / "widgets" / "42")
    planned = read_log(plan)["settings"]
    assert planned["values"]["pull_requests.base_branch"] == {
        "value": "develop",
        "source": "repository",
    }

    # The work edits the file on its branch, which never changes the settings.
    publish_first(
        plan,
        agent_runs,
        implement=writes(
            ".wonka.yaml", "version: 1\npull_requests:\n  draft: always\n"
        ),
    )

    assert github.created[0]["base"] == "develop"
    assert github.created[0]["draft"] is False
    settings = read_log(plan)["settings"]
    assert settings["file"] == ".wonka.yaml"
    assert settings["values"]["pull_requests.draft"] == {
        "value": "never",
        "source": "repository",
    }
    assert settings["toolchains"] == [
        {
            "folder": ".",
            "toolchain": "python",
            "image": "ghcr.io/astral-sh/uv:debian",
            "source": "default",
        }
    ]


def test_an_invalid_file_is_commented_once_and_the_work_goes_on(
    planned_issue: str,
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
    suite_results: list[CompletedProcess[str]],
    push_to_origin: Callable[..., None],
    tmp_path: Path,
) -> None:
    agent_runs.script = [lambda tools: PLAN]
    assert cli.main(["plan", planned_issue]) == 0
    plan = StoredPlan(tmp_path / "workspace" / "acme" / "widgets" / "42")
    push_to_origin(".wonka.yaml", "version: 1\nmerging:\n  auto_merge: yolo\n")

    publish_first(plan, agent_runs)
    github.comments = [Comment(1, "conversation", "maintainer", "OWNER", "Go.", "t")]
    agent_runs.script = [lambda tools: "Nothing to change."]
    cli.main(["apply", str(plan)])

    errors = [body for _, body in github.replies if "could not use" in body]
    assert len(errors) == 1
    assert "merging.auto_merge: yolo is the operator's alone" in errors[0]
    assert github.created, "the work was published with the operator's settings"
    assert read_log(plan)["settings"]["errors"] == [
        ".wonka.yaml: merging.auto_merge: yolo is the operator's alone; use one "
        "of never, S, M"
    ]

    push_to_origin(".wonka.yaml", "version: 1\nmerging:\n  auto_merge: huge\n")
    agent_runs.script = [lambda tools: "Nothing to change."]
    cli.main(["apply", str(plan)])

    errors = [body for _, body in github.replies if "could not use" in body]
    assert len(errors) == 2
    assert "merging.auto_merge: must be one of" in errors[1]
