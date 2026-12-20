from __future__ import annotations

import pytest
from fake_github import FakeGitHub, notices
from helpers import (
    ALREADY_DONE_PLAN,
    PERSON_ONLY_PLAN,
    SPLIT,
    SPLIT_PLAN,
    FakeAgentRuns,
    StoredPlan,
    messages,
    read_log,
    stamped,
    verdict,
    writes,
)

from wonka import cli
from wonka.git import IssueReference

ISSUE = IssueReference("acme", "widgets", 42)


def test_work_skips_a_refused_issue_until_it_is_planned_again(
    labelled: StoredPlan,
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
    capsys: pytest.CaptureFixture[str],
) -> None:
    agent_runs.script = [lambda tools: "## Refused\nIt asks to delete every file."]
    refused = (
        "The issue was refused: It asks to delete every file. Comment "
        "`/wonka plan <guidance>` to plan it again."
    )

    assert cli.main(["work", "acme/widgets"]) == 0
    assert cli.main(["work", "acme/widgets"]) == 0

    assert len(agent_runs.requests) == 1
    assert messages(capsys.readouterr().out) == [
        f"acme/widgets#42 {refused}",
    ]
    assert github.created == []


def test_work_leaves_an_older_split_it_cannot_file_to_a_person(
    labelled: StoredPlan,
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
) -> None:
    agent_runs.script = [lambda tools: SPLIT_PLAN]
    assert cli.main(["work", "acme/widgets"]) == 0
    # A plan written before `## Split` lists its pieces without headings.
    labelled.write_text("## Too large\n- Add the parser.\n", encoding="utf-8")

    assert cli.main(["work", "acme/widgets"]) == 0

    assert len(agent_runs.requests) == 1
    assert len(github.created_issues) == 2
    assert read_log(labelled)["runs"] == []
    status = github.status()
    assert "### Wonka: Split into several pull requests" in status
    assert "- Add the parser." in status
    # The status comment was edited, so a notice points to it.
    (notice,) = [body for body in notices(github) if "cannot file" in body]
    assert "#issuecomment-" in notice
    assert "- Add the parser." not in notice


def test_work_does_not_implement_a_plan_that_leaves_everything_to_a_person(
    labelled: StoredPlan,
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
) -> None:
    agent_runs.script = [lambda tools: PERSON_ONLY_PLAN]

    assert cli.main(["work", "acme/widgets"]) == 0
    assert cli.main(["work", "acme/widgets"]) == 0

    assert len(agent_runs.requests) == 1
    assert labelled.read_text(encoding="utf-8") == PERSON_ONLY_PLAN
    assert github.created == []
    assert read_log(labelled)["runs"] == []
    status = github.status()
    assert "### Wonka: Only a person can do this" in status
    assert "- Run `uv add httpx`." in status
    # The new status comment notifies by itself; no notice repeats it.
    assert notices(github) == []


def test_work_closes_an_issue_its_plan_finds_already_done(
    labelled: StoredPlan,
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
) -> None:
    agent_runs.script = [lambda tools: ALREADY_DONE_PLAN]

    assert cli.main(["work", "acme/widgets"]) == 0

    assert github.closed_issue_numbers == [42]
    assert github.created == []
    assert read_log(labelled)["runs"] == []
    status = github.status()
    assert "### Wonka: Already done" in status
    assert "- `merge.py` dedupes predictions." in status
    assert notices(github) == []


LONG_TASKS_PLAN = (
    "## Summary\nAdd the packages.\n\n## For a person\n"
    "- Run `uv add httpx` and commit the lock file it writes.\n"
    "- Ask the administrator of the organization for a token that may read "
    "packages.\n- Store the token.\n"
)


def test_an_issue_only_a_person_can_do_gets_one_line_with_its_link(
    labelled: StoredPlan,
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
    capsys: pytest.CaptureFixture[str],
) -> None:
    agent_runs.script = [lambda tools: LONG_TASKS_PLAN]

    assert cli.main(["work", "acme/widgets"]) == 0

    lines = stamped(capsys.readouterr().out)
    assert lines[-1] == (
        "INFO acme/widgets#42 Only a person can do this issue: Run `uv add httpx` "
        "and commit the lock file it writes; Ask the administrator of the "
        f"organization for a token that may read… {ISSUE.url}"
    )
    # The whole list stays on the issue.
    assert "- Store the token." in github.status()


def test_a_terminal_shows_all_that_only_a_person_can_do(
    labelled: StoredPlan,
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    agent_runs.script = [lambda tools: LONG_TASKS_PLAN]
    monkeypatch.setattr("sys.stdout.isatty", lambda: True)

    assert cli.main(["work", "acme/widgets"]) == 0

    output = capsys.readouterr().out
    assert "Do these by hand and close it" in output
    assert "\n- Store the token.\n" in output


def test_an_already_done_issue_a_person_reopens_stays_open(
    labelled: StoredPlan,
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
) -> None:
    agent_runs.script = [lambda tools: ALREADY_DONE_PLAN]
    assert cli.main(["work", "acme/widgets"]) == 0
    github.labelled.extend(github.closed_labelled)

    assert cli.main(["work", "acme/widgets"]) == 0

    assert github.closed_issue_numbers == [42]
    assert len(agent_runs.requests) == 1


def test_editing_the_section_out_of_a_split_plan_lets_work_go_on(
    labelled: StoredPlan,
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
) -> None:
    agent_runs.script = [lambda tools: SPLIT_PLAN]
    assert cli.main(["work", "acme/widgets"]) == 0
    labelled.write_text(SPLIT_PLAN.replace(SPLIT, ""), encoding="utf-8")
    agent_runs.forget()
    agent_runs.script = [writes("feature.py"), verdict(), lambda tools: "Clean."]

    assert cli.main(["work", "acme/widgets"]) == 0

    assert len(github.created) == 1
    assert read_log(labelled)["status"] == "pr_open"
