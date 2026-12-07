from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from subprocess import CompletedProcess
from typing import cast

import pytest
from fake_github import FakeGitHub
from helpers import (
    FakeAgentRuns,
    Step,
    StoredPlan,
    configure,
    failed,
    fenced,
    publish_first,
    read_log,
    subjects,
    verdict,
    writes,
)
from langchain_core.language_models import BaseChatModel
from langchain_core.tools import BaseTool

from wonka import cli
from wonka.apply.commit import usable_subject
from wonka.apply.publish import pull_request_text
from wonka.apply.review import GUIDELINES_CRITERION
from wonka.git import Comment, Repository
from wonka.guidelines import MAX_GUIDELINES_CHARS, guidelines_section

AGENTS = "Commit messages: `[widgets] <summary>`.\nEvery change needs a test."
SKILL = "---\nname: release\ndescription: Cut a release.\n---\nRun `make release`.\n"


def guidelines_verdict(met: bool = True) -> Step:
    def step(tools: dict[str, BaseTool]) -> str:
        verdict()(tools)
        tools["record_criterion"].invoke(
            {"criterion": GUIDELINES_CRITERION, "met": met, "evidence": "checked"}
        )
        return "Reviewed."

    return step


@pytest.fixture
def guided(push_to_origin: Callable[..., None]) -> None:
    """Give the default branch an AGENTS.md before the first implementation."""
    push_to_origin("AGENTS.md", f"{AGENTS}\n")


def test_the_guideline_files_of_a_repository_are_read_but_not_links(
    tmp_path: Path,
) -> None:
    (tmp_path / ".github").mkdir()
    (tmp_path / "AGENTS.md").write_text("Use tabs.\n", encoding="utf-8")
    (tmp_path / ".github" / "CONTRIBUTING.md").write_text("Sign off.\n")
    (tmp_path / "secret.txt").write_text("hidden\n", encoding="utf-8")
    (tmp_path / "CLAUDE.md").symlink_to(tmp_path / "secret.txt")
    (tmp_path / "NOTES.md").write_text("Not a guideline.\n", encoding="utf-8")

    assert Repository(tmp_path).guidelines() == [
        ("AGENTS.md", "Use tabs.\n"),
        (".github/CONTRIBUTING.md", "Sign off.\n"),
    ]


def test_the_guidelines_section_fences_each_file_and_says_when_it_is_cut(
    tmp_path: Path,
) -> None:
    assert guidelines_section(Repository(tmp_path)) == ""

    (tmp_path / "AGENTS.md").write_text("Use tabs.", encoding="utf-8")
    assert guidelines_section(Repository(tmp_path)) == (
        "The repository's guidelines for contributors:\n"
        '<guidelines path="AGENTS.md">\nUse tabs.\n</guidelines>'
    )

    (tmp_path / "CONTRIBUTING.md").write_text("q" * MAX_GUIDELINES_CHARS)
    section = guidelines_section(Repository(tmp_path))
    assert section.count("q") == MAX_GUIDELINES_CHARS - len("Use tabs.")
    assert section.endswith(
        f"The guidelines and skill index were cut at {MAX_GUIDELINES_CHARS} characters."
    )


def test_the_skill_index_follows_the_guidelines_within_their_limit(
    tmp_path: Path,
) -> None:
    skill = tmp_path / ".agents" / "skills" / "release"
    skill.mkdir(parents=True)
    (skill / "SKILL.md").write_text(SKILL, encoding="utf-8")
    assert guidelines_section(Repository(tmp_path)).endswith(
        "with your reading tools.\n<skills>\n"
        "- release (.agents/skills/release/SKILL.md): Cut a release.\n</skills>"
    )
    assert guidelines_section(Repository(tmp_path), skills=False) == ""

    (tmp_path / "AGENTS.md").write_text("x" * (MAX_GUIDELINES_CHARS - 10))
    section = guidelines_section(Repository(tmp_path))
    assert "<skills>\n- release \n</skills>" in section
    assert section.endswith(
        f"The guidelines and skill index were cut at {MAX_GUIDELINES_CHARS} characters."
    )


def test_every_agent_receives_the_guidelines_and_the_review_checks_them(
    planned_issue: str,
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
    suite_results: list[CompletedProcess[str]],
    guided: None,
    tmp_path: Path,
) -> None:
    assert cli.main(["plan", planned_issue]) == 0
    plan = StoredPlan(tmp_path / "workspace" / "acme" / "widgets" / "42")
    agent_runs.script = [
        writes("feature.py"),
        guidelines_verdict(),
        lambda tools: "Clean.",
    ]

    assert cli.main(["apply", str(plan)]) == 0

    planning, implementation, review, refactor = agent_runs.requests
    for request in (planning, implementation, review, refactor):
        assert fenced(request, "guidelines") == AGENTS
    criteria = read_log(plan)["runs"][0]["rounds"][0]["review"]["criteria"]
    assert criteria[-1] == {
        "criterion": GUIDELINES_CRITERION,
        "met": True,
        "evidence": "checked",
    }
    _, pull_request_request = agent_runs.model.calls[0]
    assert fenced(pull_request_request, "guidelines") == AGENTS


def test_the_plan_implement_and_review_agents_get_the_skill_index(
    planned_issue: str,
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
    suite_results: list[CompletedProcess[str]],
    guided: None,
    push_to_origin: Callable[..., None],
    tmp_path: Path,
) -> None:
    push_to_origin(".claude/skills/release/SKILL.md", SKILL)
    assert cli.main(["plan", planned_issue]) == 0
    plan = StoredPlan(tmp_path / "workspace" / "acme" / "widgets" / "42")
    agent_runs.script = [
        writes("feature.py"),
        guidelines_verdict(),
        lambda tools: "Clean.",
    ]

    assert cli.main(["apply", str(plan)]) == 0

    planning, implementation, review, _ = agent_runs.requests
    for request in (planning, implementation, review):
        assert fenced(request, "skills") == (
            "- release (.claude/skills/release/SKILL.md): Cut a release."
        )
    _, pull_request_request = agent_runs.model.calls[0]
    assert "<skills>" not in pull_request_request


def test_lessons_are_learned_against_the_guidelines(
    plan: StoredPlan,
    agent_runs: FakeAgentRuns,
    suite_results: list[CompletedProcess[str]],
    guided: None,
) -> None:
    suite_results.append(failed("E   would reformat feature.py"))
    agent_runs.script = [
        writes("feature.py"),
        writes("feature.py", "VALUE = 2\n"),
        guidelines_verdict(),
    ]

    assert cli.main(["apply", str(plan)]) == 0

    (lessons_request,) = [
        request for name, request in agent_runs.model.calls if name == "lessons.md"
    ]
    assert fenced(lessons_request, "guidelines") == AGENTS


def test_a_review_without_a_verdict_on_the_guidelines_does_not_pass(
    plan: StoredPlan, agent_runs: FakeAgentRuns, guided: None
) -> None:
    configure("[apply]\nmax_rounds = 1\n")
    agent_runs.script = [writes("feature.py"), verdict()]

    assert cli.main(["apply", str(plan)]) == 1

    criteria = read_log(plan)["runs"][0]["rounds"][0]["review"]["criteria"]
    assert criteria[-1] == {
        "criterion": GUIDELINES_CRITERION,
        "met": False,
        "evidence": "The review recorded no verdict on this criterion.",
    }


def test_commits_follow_the_repository_s_own_message_format(
    plan: StoredPlan,
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
    guided: None,
    origin: Path,
) -> None:
    agent_runs.model.answers["pull_request.md"] = "[widgets] Add the feature\n\nBody."
    agent_runs.model.answers["commit.md"] = "[widgets] Clean up the feature"
    agent_runs.script = [
        writes("feature.py"),
        guidelines_verdict(),
        writes("feature.py", "VALUE = 2\n", "Tidied."),
        guidelines_verdict(),
    ]

    assert cli.main(["apply", str(plan)]) == 0

    assert subjects(origin) == [
        "[widgets] Clean up the feature",
        "[widgets] Add the feature (#42)",
    ]
    assert github.created[0]["title"] == "[widgets] Add the feature (#42)"
    _, commit_request = next(
        call for call in agent_runs.model.calls if call[0] == "commit.md"
    )
    assert commit_request.startswith(
        "Write the message of a commit that cleans up the implementation"
    )
    assert fenced(commit_request, "guidelines") == AGENTS
    assert fenced(commit_request, "changed_files") == "- feature.py"
    assert fenced(commit_request, "report") == "Tidied."


def test_a_commit_message_that_cannot_be_used_falls_back_to_wonka_s_own(
    plan: StoredPlan, agent_runs: FakeAgentRuns, github: FakeGitHub, origin: Path
) -> None:
    publish_first(plan, agent_runs)
    github.comments = [
        Comment(1, "conversation", "maintainer", "OWNER", "Rename it.", "t1")
    ]
    agent_runs.model.answers["commit.md"] = "Renamed it as asked"
    agent_runs.script = [writes("feature.py", "RENAMED = 1\n"), verdict()]

    assert cli.main(["apply", str(plan)]) == 0

    assert subjects(origin)[0] == "fix: address review comments (#42)"


@pytest.mark.parametrize("guidelines", [AGENTS, ""])
def test_a_message_wrapped_in_a_code_block_is_unwrapped(
    plan: StoredPlan,
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
    origin: Path,
    request: pytest.FixtureRequest,
    guidelines: str,
) -> None:
    if guidelines:
        request.getfixturevalue("guided")
    agent_runs.model.answers["pull_request.md"] = (
        "```markdown\nfeat: add the feature\n\nAdds it.\n```"
    )
    agent_runs.model.answers["commit.md"] = "```text\nrefactor: tidy the feature\n```"
    agent_runs.script = [
        writes("feature.py"),
        guidelines_verdict() if guidelines else verdict(),
        writes("feature.py", "VALUE = 2\n", "Tidied."),
        guidelines_verdict() if guidelines else verdict(),
    ]

    assert cli.main(["apply", str(plan)]) == 0

    assert subjects(origin) == [
        "refactor: tidy the feature",
        "feat: add the feature (#42)",
    ]
    assert github.created[0]["body"].startswith("Adds it.\n\nCloses #42")


def test_a_code_fence_is_never_a_subject() -> None:
    assert not usable_subject("```text", AGENTS)
    assert not usable_subject("```", "")


def test_a_title_in_the_repository_s_format_is_kept_only_with_guidelines(
    agent_runs: FakeAgentRuns,
) -> None:
    agent_runs.model.answers["pull_request.md"] = "[widgets] Add it\n\nBody."

    def title(guidelines: str) -> str:
        text, _, _ = pull_request_text(
            model=cast(BaseChatModel, agent_runs.model),
            issue={"url": "", "number": 42, "title": "Add a feature"},
            mention="#42",
            plan="Plan",
            report="Report",
            changed_files=["app.py"],
            template=None,
            guidelines=guidelines,
        )
        return text

    assert title(AGENTS) == "[widgets] Add it (#42)"
    assert title("") == "feat: Add a feature (#42)"
