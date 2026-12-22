from __future__ import annotations

import pytest
from fake_github import FakeGitHub
from helpers import (
    ISSUE_URL,
    FakeAgentRuns,
    StoredPlan,
    assert_timed_in_order,
    configure,
    read_log,
    verdict,
    write_profiles,
    writes,
)

from wonka import cli
from wonka.git import Comment
from wonka.models import ModelFactory
from wonka.providers import ModelSettings

PROFILES = """
[coder]
provider = "anthropic"
model = "claude-opus-5-5"
reasoning_effort = "medium"

[coder-high]
provider = "anthropic"
model = "claude-opus-5-5"
reasoning_effort = "high"

[local]
provider = "ollama"
model = "qwen3-coder"
timeout_seconds = 600

[cheap]
provider = "anthropic"
model = "claude-haiku-5-5"
"""
CONFIG = """
[roles]
default = "coder"
plan = "coder-high"
review = "local"
triage = "cheap"
commit = "cheap"
reply = "openai:gpt-5.6-Terra"

[max_agent_steps]
plan = 30
review = 60
"""
CODER = "anthropic:claude-opus-5-5"
LOCAL = "ollama:qwen3-coder"
CHEAP = "anthropic:claude-haiku-5-5"


@pytest.fixture
def used(
    agent_runs: FakeAgentRuns, monkeypatch: pytest.MonkeyPatch
) -> list[ModelSettings]:
    """Configure the roles and record the settings of every model created."""
    write_profiles(PROFILES)
    configure(CONFIG)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "anthropic-key")
    created: list[ModelSettings] = []

    def create(settings: ModelSettings) -> object:
        created.append(settings)
        return agent_runs.model

    monkeypatch.setattr(ModelFactory, "create", create)
    return created


def steps(agent_runs: FakeAgentRuns) -> list[int]:
    return [config["recursion_limit"] for config in agent_runs.configs]


@pytest.mark.parametrize("typed", [ISSUE_URL, "acme/widgets#42"])
def test_planning_uses_the_plan_role(
    typed: str,
    plan: StoredPlan,
    agent_runs: FakeAgentRuns,
    used: list[ModelSettings],
) -> None:
    assert cli.main(["plan", typed]) == 0

    (settings,) = used
    assert (settings.label, settings.reasoning_effort) == (CODER, "high")
    assert steps(agent_runs) == [30]
    assert read_log(plan)["planning"][-1]["model"] == CODER


def test_each_step_of_apply_uses_its_role(
    plan: StoredPlan,
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
    used: list[ModelSettings],
) -> None:
    agent_runs.script = [
        writes("feature.py"),
        verdict(),
        writes("feature.py", "VALUE = 2\n", "Tidied."),
        verdict(),
    ]

    assert cli.main(["apply", str(plan)]) == 0

    assert [settings.label for settings in used] == [
        CODER,
        LOCAL,
        CODER,
        CODER,
        LOCAL,
        CHEAP,
    ]
    assert [settings.timeout for settings in used] == [120, 600, 120, 120, 600, 120]
    assert steps(agent_runs) == [120, 60, 60, 60]
    run = read_log(plan)["runs"][0]
    assert run["rounds"][0]["model"] == CODER
    assert run["rounds"][0]["review"]["model"] == LOCAL
    assert run["refactor"]["outcome"] == "applied"
    assert run["refactor"]["model"] == CODER
    assert run["refactor"]["review"]["model"] == LOCAL
    model_calls = run["model_calls"]
    assert [(call["purpose"], call["model"]) for call in model_calls] == [
        ("pull_request", CODER),
        ("commit", CHEAP),
    ]
    assert [call["usage"] for call in model_calls] == [{}, {}]
    assert_timed_in_order(*model_calls)

    agent_runs.forget()
    used.clear()
    github.comments = [
        Comment(1, "conversation", "maintainer", "OWNER", "Rename it.", "t1")
    ]
    agent_runs.script = [writes("feature.py", "RENAMED = 1\n"), verdict()]

    assert cli.main(["apply", str(plan)]) == 0

    assert [settings.label for settings in used] == [
        CHEAP,
        CODER,
        CODER,
        LOCAL,
        CHEAP,
        "openai:gpt-5.6-Terra",
        CODER,
    ]
    assert [call["model"] for call in read_log(plan)["runs"][1]["model_calls"]] == [
        CHEAP,
        CODER,
        CHEAP,
        "openai:gpt-5.6-Terra",
        CODER,
    ]
