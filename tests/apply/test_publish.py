from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import cast

import pytest
from helpers import (
    ISSUE_URL,
    FakeAgentRuns,
    FakeGitHub,
    fenced,
    read_log,
    verdict,
    writes,
)
from langchain_core.language_models import BaseChatModel

from wonka import cli
from wonka.apply.publish import FOR_A_PERSON, for_a_person, pull_request_text


def test_an_agent_that_changes_nothing_opens_no_pull_request(
    plan: Path,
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
    assert not (plan.parent / "run.lock").exists()


def test_pull_request_uses_the_template_from_the_repository(
    plan: Path,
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


def _text(agent_runs: FakeAgentRuns, answer: str) -> tuple[str, str]:
    agent_runs.model.answers["pull_request.md"] = answer
    title, body, _ = pull_request_text(
        model=cast(BaseChatModel, agent_runs.model),
        issue={"url": ISSUE_URL, "number": 42, "title": "Add a feature"},
        mention="#42",
        plan="Plan",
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


def test_for_a_person_returns_the_section_until_the_next_heading() -> None:
    plan = (
        "# Plan\n\n"
        "## For a person\n\n"
        "- Enable the feature flag.\n\n"
        "## Risks and open questions\n\n"
        "Nothing.\n"
    )

    assert for_a_person(plan) == "## For a person\n\n- Enable the feature flag."


def test_for_a_person_is_none_without_the_section() -> None:
    assert for_a_person("# Plan\n\n## Summary\n\nOne paragraph.\n") is None


def test_pull_request_description_repeats_the_for_a_person_section(
    plan: Path, agent_runs: FakeAgentRuns, github: FakeGitHub
) -> None:
    plan.write_text(
        "# Generated plan\n\n"
        "## For a person\n\n"
        "- Enable the feature flag in the repository settings.\n",
        encoding="utf-8",
    )
    agent_runs.script = [writes("feature.py"), verdict()]

    assert cli.main(["apply", str(plan)]) == 0

    body = github.created[0]["body"]
    section = "## For a person\n\n- Enable the feature flag in the repository settings."
    assert body.count(FOR_A_PERSON) == 1
    assert body.count(section) == 1
    assert body.count("- Enable the feature flag in the repository settings.") == 1
    assert body.index("Closes #42") < body.index(FOR_A_PERSON)


def test_pull_request_description_without_a_for_a_person_section(
    plan: Path, agent_runs: FakeAgentRuns, github: FakeGitHub
) -> None:
    agent_runs.script = [writes("feature.py"), verdict()]

    assert cli.main(["apply", str(plan)]) == 0

    assert FOR_A_PERSON not in github.created[0]["body"]


def test_the_for_a_person_section_is_not_duplicated(
    plan: Path, agent_runs: FakeAgentRuns, github: FakeGitHub
) -> None:
    plan.write_text(
        "# Generated plan\n\n"
        "## For a person\n\n"
        "- Enable the feature flag in the repository settings.\n",
        encoding="utf-8",
    )
    agent_runs.model.answers["pull_request.md"] = (
        "feat: add the feature\n\nAdds the feature.\n\n"
        "## For a Person\n\n- Written by the writer.\n"
    )
    agent_runs.script = [writes("feature.py"), verdict()]

    assert cli.main(["apply", str(plan)]) == 0

    body = github.created[0]["body"]
    assert body.lower().count(FOR_A_PERSON.lower()) == 1
    assert "- Written by the writer." in body
    assert "- Enable the feature flag in the repository settings." not in body
