from __future__ import annotations

from collections.abc import Callable
from typing import cast

import pytest
from fake_github import FakeGitHub
from helpers import (
    ISSUE_URL,
    FakeAgentRuns,
    StoredPlan,
    fenced,
    read_log,
    verdict,
    writes,
)
from langchain_core.language_models import BaseChatModel

from wonka import cli
from wonka.apply.publish import REFACTOR_NOTE, pull_request_text
from wonka.plan.sections import FOR_A_PERSON


def test_an_agent_that_changes_nothing_opens_no_pull_request(
    plan: StoredPlan,
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
    capsys: pytest.CaptureFixture[str],
) -> None:
    agent_runs.script = [lambda tools: "Nothing needed.", verdict()]

    with pytest.raises(SystemExit, match="2"):
        cli.main(["apply", str(plan)])

    assert "changed nothing" in capsys.readouterr().err
    assert github.created == []
    log = read_log(plan)
    assert log["status"] == "failed"
    assert log["runs"][0]["outcome"] == "error"
    assert "changed nothing" in log["runs"][0]["error"]
    assert not plan.workspace.store.held(plan.workspace.issue)


def test_pull_request_uses_the_template_from_the_repository(
    plan: StoredPlan,
    agent_runs: FakeAgentRuns,
    push_to_origin: Callable[..., None],
) -> None:
    push_to_origin(".github/pull_request_template.md", "## What changed\n")
    agent_runs.script = [writes("feature.py"), verdict()]

    cli.main(["apply", str(plan)])

    name, request = agent_runs.model.calls[0]
    assert name == "pull_request.md"
    assert fenced(request, "template") == "## What changed\n"
    assert fenced(request, "issue_title") == "Add a feature"
    assert "- feature.py" in request


def _text(
    agent_runs: FakeAgentRuns, answer: str, plan: str = "Plan"
) -> tuple[str, str]:
    agent_runs.model.answers["pull_request.md"] = answer
    title, body, _ = pull_request_text(
        model=cast(BaseChatModel, agent_runs.model),
        issue={"url": ISSUE_URL, "number": 42, "title": "Add a feature"},
        mention="#42",
        plan=plan,
        report="Report",
        changed_files=["app.py"],
        template=None,
        guidelines="",
    )
    return title, body


def test_pull_request_title_falls_back_to_the_issue_title(
    agent_runs: FakeAgentRuns,
) -> None:
    assert _text(agent_runs, "Added the feature\n\nBody.") == (
        "feat: Add a feature (#42)",
        "Body.\n\nCloses #42",
    )


def test_pull_request_text_keeps_a_valid_title_and_an_existing_issue_link(
    agent_runs: FakeAgentRuns,
) -> None:
    assert _text(agent_runs, "fix(api)!: drop v1 (#42)\n\nBody.\n\nFixes #42") == (
        "fix(api)!: drop v1 (#42)",
        "Body.\n\nFixes #42",
    )


def test_pull_request_text_drops_the_writers_for_a_person_section(
    agent_runs: FakeAgentRuns,
) -> None:
    answer = "feat: add it\n\nBody.\n\n## For a Person\n\n- Enable it.\n\nCloses #42"

    assert _text(agent_runs, answer)[1] == "Body.\n\nCloses #42"


def test_the_for_a_person_section_ends_the_description_after_the_notes(
    plan: StoredPlan, agent_runs: FakeAgentRuns, github: FakeGitHub
) -> None:
    plan.write_text(
        "# Generated plan\n\n## Steps\n1. Add feature.py.\n\n"
        "## For a person\n\n- Enable the flag.\n\n## Risks\n",
        encoding="utf-8",
    )
    agent_runs.script = [
        writes("feature.py", "VALUE = 1\n"),
        verdict(),
        writes("feature.py", "VALUE = 1  # tidy\n", "Split the function."),
        verdict(),
    ]

    assert cli.main(["apply", str(plan)]) == 0

    assert github.created[0]["body"] == (
        f"Adds the feature.\n\nCloses #42\n\n{REFACTOR_NOTE}\n\n"
        "## For a person\n\n- Enable the flag.\n\n— wonka[bot]"
    )


def test_a_plan_without_the_section_adds_none_to_the_description(
    plan: StoredPlan, agent_runs: FakeAgentRuns, github: FakeGitHub
) -> None:
    agent_runs.script = [writes("feature.py"), verdict()]

    assert cli.main(["apply", str(plan)]) == 0

    assert FOR_A_PERSON not in github.created[0]["body"]
