from __future__ import annotations

import json
import os
import subprocess
from collections.abc import Callable
from pathlib import Path
from subprocess import CompletedProcess

import pytest
from helpers import (
    BRANCH,
    PULL_REQUEST_URL,
    FakeAgentRuns,
    FakeGitHub,
    configure,
    failed,
    fenced,
    git,
    publish_first,
    read_log,
    verdict,
    writes,
)

from wonka import cli, environment
from wonka.git import Comment
from wonka.implement import command as implement_command
from wonka.implement.command import branch_name
from wonka.implement.review import SECURITY_CRITERION


def test_first_run_publishes_a_pull_request(
    plan: Path,
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
    origin: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    agent_runs.script = [writes("feature.py"), verdict()]

    assert cli.main(["implement", str(plan)]) == 0

    assert capsys.readouterr().out.strip() == PULL_REQUEST_URL
    assert agent_runs.requests[0].startswith("Implement the plan below")
    assert "# Generated plan" in agent_runs.requests[0]
    assert "Audit log" not in agent_runs.requests[0]
    assert "+VALUE = 1" in agent_runs.requests[1]
    commit = git(origin, "rev-parse", BRANCH)
    assert git(origin, "log", "-1", "--format=%s", BRANCH) == (
        "feat: add the feature (#42)"
    )
    assert git(origin, "show", f"{BRANCH}:feature.py") == "VALUE = 1"
    assert git(origin, "log", "-1", "--format=%an <%ae> / %cn", BRANCH) == (
        "wonka[bot] <wonka-bot@noreply.invalid> / wonka[bot]"
    )
    assert github.created == [
        {
            "slug": "acme/widgets",
            "branch": BRANCH,
            "base": "main",
            "title": "feat: add the feature (#42)",
            "body": "Adds the feature.\n\nCloses #42\n\n— wonka[bot]",
            "draft": True,
        }
    ]
    assert github.replies == []
    assert (plan.parent / "report.md").read_text(encoding="utf-8") == "Changed files."
    assert not (plan.parent / "run.lock").exists()
    log = read_log(plan)
    assert log["status"] == "pr_open"
    assert log["branch"] == BRANCH
    assert log["head_commit"] == commit
    assert log["pull_request"] == {"number": 7, "url": PULL_REQUEST_URL}
    assert log["criteria"] == [
        {"criterion": "The feature works", "met": True, "evidence": "tests cover it"},
        {"criterion": SECURITY_CRITERION, "met": True, "evidence": "none is broken"},
    ]
    assert len(log["plan_sha256"]) == 64
    (run,) = log["runs"]
    assert (run["trigger"], run["outcome"]) == ("plan", "published")
    assert run["finished_at"]
    assert [call["purpose"] for call in run["model_calls"]] == ["pull_request"]
    assert run["refactor"]["outcome"] == "nothing"
    (entry,) = run["rounds"]
    assert entry["input"] == "plan"
    assert entry["report"] == "Changed files."
    assert entry["tests"] == {"exit_code": 0, "output_tail": ""}
    assert entry["review"]["passed"] is True


def test_commits_use_the_configured_email_domain(
    plan: Path, agent_runs: FakeAgentRuns, github: FakeGitHub, origin: Path
) -> None:
    configure('[github]\ncommit_email_domain = "acme.com"\n')
    agent_runs.script = [writes("feature.py"), verdict()]

    assert cli.main(["implement", str(plan)]) == 0

    assert git(origin, "log", "-1", "--format=%an <%ae> / %cn <%ce>", BRANCH) == (
        "wonka[bot] <wonka-bot@acme.com> / wonka[bot] <wonka-bot@acme.com>"
    )


def test_calling_again_without_news_does_nothing(
    plan: Path,
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
    capsys: pytest.CaptureFixture[str],
) -> None:
    publish_first(plan, agent_runs)
    capsys.readouterr()

    assert cli.main(["implement", str(plan)]) == 0

    assert capsys.readouterr().out.strip() == (
        f"Nothing to do. Pull request: {PULL_REQUEST_URL}"
    )
    assert agent_runs.requests == []
    assert [name for name, _ in agent_runs.model.calls] == ["pull_request.md"]
    assert len(read_log(plan)["runs"]) == 1
    assert len(github.created) == 1


def test_running_out_of_rounds_fails_without_publishing_then_resumes(
    plan: Path,
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
    suite_results: list[CompletedProcess[str]],
    origin: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    configure("[implement]\nmax_rounds = 2\n")
    suite_results.extend([failed("first failure"), failed("second failure")])
    agent_runs.script = [
        writes("feature.py"),
        verdict(),
        writes("feature.py", "VALUE = 2\n"),
        verdict(),
    ]

    assert cli.main(["implement", str(plan)]) == 1

    assert "The tests still fail:\nsecond failure" in capsys.readouterr().err
    assert github.created == []
    assert BRANCH not in git(origin, "branch", "--list")
    assert (plan.parent / "repo" / "feature.py").read_text() == "VALUE = 2\n"
    log = read_log(plan)
    assert log["status"] == "failed"
    assert log["runs"][0]["outcome"] == "failed"
    assert len(log["runs"][0]["rounds"]) == 2

    agent_runs.forget()
    agent_runs.script = [writes("feature.py", "VALUE = 3\n"), verdict()]

    assert cli.main(["implement", str(plan)]) == 0

    request = agent_runs.requests[0]
    assert request.startswith("Earlier work on this plan did not finish.")
    assert "- feature.py" in request
    history = json.loads(fenced(request, "audit_log"))
    assert [item["tests"]["output_tail"] for item in history["rounds"]] == [
        "first failure",
        "second failure",
    ]
    log = read_log(plan)
    assert log["status"] == "pr_open"
    assert log["runs"][1]["trigger"] == "resume"
    assert git(origin, "show", f"{BRANCH}:feature.py") == "VALUE = 3"


def test_an_edited_plan_is_applied_to_the_existing_pull_request(
    plan: Path, agent_runs: FakeAgentRuns, github: FakeGitHub, origin: Path
) -> None:
    publish_first(plan, agent_runs)
    plan.write_text("# Generated plan\n\nAlso add docs.\n", encoding="utf-8")
    agent_runs.script = [writes("README.md", "# Docs\n"), verdict()]

    assert cli.main(["implement", str(plan)]) == 0

    assert agent_runs.requests[0].startswith("The plan changed after the work")
    assert "Also add docs." in agent_runs.requests[0]
    assert git(origin, "log", "-1", "--format=%s", BRANCH) == (
        "feat: update implementation (#42)"
    )
    assert len(github.created) == 1
    assert read_log(plan)["runs"][1]["trigger"] == "plan_updated"


def test_an_existing_branch_for_the_issue_is_reused_and_pulled(
    plan: Path,
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
    origin: Path,
    push_to_origin: Callable[..., None],
) -> None:
    git(origin, "branch", "wonka/42-old-title", "main")
    push_to_origin("remote.py", "REMOTE = 1\n", branch="wonka/42-old-title")
    agent_runs.script = [writes("feature.py"), verdict()]

    assert cli.main(["implement", str(plan)]) == 0

    assert read_log(plan)["branch"] == "wonka/42-old-title"
    assert github.created[0]["branch"] == "wonka/42-old-title"
    assert git(origin, "show", "wonka/42-old-title:remote.py") == "REMOTE = 1"
    assert git(origin, "show", "wonka/42-old-title:feature.py") == "VALUE = 1"


def test_a_branch_outside_the_prefix_is_left_to_its_owner(
    plan: Path,
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
    origin: Path,
    push_to_origin: Callable[..., None],
) -> None:
    git(origin, "branch", "42-someones-work", "main")
    push_to_origin("theirs.py", "THEIRS = 1\n", branch="42-someones-work")
    theirs = git(origin, "rev-parse", "42-someones-work")
    agent_runs.script = [writes("feature.py"), verdict()]

    assert cli.main(["implement", str(plan)]) == 0

    assert read_log(plan)["branch"] == BRANCH
    assert git(origin, "rev-parse", "42-someones-work") == theirs
    assert "theirs.py" not in git(origin, "ls-tree", "--name-only", BRANCH)


def test_the_prefix_of_new_branches_can_be_configured(
    plan: Path,
    agent_runs: FakeAgentRuns,
    origin: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    configure('[github]\nbranch_prefix = "bot/"\n')
    agent_runs.script = [writes("feature.py"), verdict()]

    assert cli.main(["implement", str(plan)]) == 0

    assert read_log(plan)["branch"] == "bot/42-add-a-feature"
    assert git(origin, "show", "bot/42-add-a-feature:feature.py") == "VALUE = 1"


def test_the_branch_is_rebased_onto_new_default_branch_commits(
    plan: Path,
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
    origin: Path,
    push_to_origin: Callable[..., None],
) -> None:
    publish_first(plan, agent_runs)
    push_to_origin("upstream.py", "UPSTREAM = 1\n")
    github.comments = [
        Comment(1, "conversation", "maintainer", "OWNER", "Rename.", "t")
    ]
    agent_runs.script = [writes("feature.py", "RENAMED = 1\n"), verdict()]

    assert cli.main(["implement", str(plan)]) == 0

    assert git(origin, "show", f"{BRANCH}:upstream.py") == "UPSTREAM = 1"
    assert git(origin, "show", f"{BRANCH}:feature.py") == "RENAMED = 1"
    people = git(origin, "log", "--format=%an / %cn", f"main..{BRANCH}")
    assert set(people.splitlines()) == {"wonka[bot] / wonka[bot]"}


def test_a_rebase_left_by_an_interrupted_call_is_aborted_and_the_call_goes_on(
    plan: Path,
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
    push_to_origin: Callable[..., None],
    capsys: pytest.CaptureFixture[str],
) -> None:
    publish_first(plan, agent_runs)
    push_to_origin("upstream.py", "UPSTREAM = 1\n")
    clone = plan.parent / "repo"
    with pytest.raises(subprocess.CalledProcessError):
        git(clone, "rebase", "--exec", "false", "HEAD~1")
    capsys.readouterr()

    assert cli.main(["implement", str(plan)]) == 0

    assert not (clone / ".git" / "rebase-merge").exists()
    assert git(clone, "branch", "--show-current") == BRANCH
    assert (clone / "upstream.py").is_file()
    assert capsys.readouterr().out.startswith("Nothing to do.")


def test_dependencies_are_installed_in_the_clone(
    plan: Path, agent_runs: FakeAgentRuns, monkeypatch: pytest.MonkeyPatch
) -> None:
    installed: list[Path] = []
    monkeypatch.setattr(
        implement_command,
        "install_dependencies",
        lambda repository, timeout: installed.append(repository),
    )
    agent_runs.script = [writes("feature.py"), verdict()]

    cli.main(["implement", str(plan)])

    assert installed == [plan.parent / "repo"]


def test_tests_that_fail_before_any_change_stop_the_run_before_it_starts(
    plan: Path,
    agent_runs: FakeAgentRuns,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(
        environment, "run_pytest", lambda repository, timeout: failed("1 failed")
    )

    with pytest.raises(SystemExit, match="2"):
        cli.main(["implement", str(plan)])

    assert "fail before any change" in capsys.readouterr().err
    assert agent_runs.requests == []
    assert read_log(plan)["runs"] == []


def test_a_passing_baseline_is_remembered_by_the_default_branch_tree(
    plan: Path, agent_runs: FakeAgentRuns, origin: Path
) -> None:
    agent_runs.script = [writes("feature.py"), verdict()]

    assert cli.main(["implement", str(plan)]) == 0

    record = plan.parent.parent / "baseline"
    assert record.read_text() == git(origin, "rev-parse", "main^{tree}") + "\n"


@pytest.mark.parametrize("same_tree", [True, False])
def test_the_baseline_runs_again_only_when_the_default_branch_files_changed(
    plan: Path,
    agent_runs: FakeAgentRuns,
    origin: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    same_tree: bool,
) -> None:
    tree = git(origin, "rev-parse", "main^{tree}")
    passed = tree if same_tree else "0" * len(tree)
    (plan.parent.parent / "baseline").write_text(f"{passed}\n")
    monkeypatch.setattr(
        environment, "run_pytest", lambda repository, timeout: failed("1 failed")
    )
    agent_runs.script = [writes("feature.py"), verdict()]

    if same_tree:
        assert cli.main(["implement", str(plan)]) == 0
    else:
        with pytest.raises(SystemExit, match="2"):
            cli.main(["implement", str(plan)])
        assert "fail before any change" in capsys.readouterr().err
        assert agent_runs.requests == []


def test_work_in_progress_is_not_tested_as_a_baseline(
    plan: Path,
    agent_runs: FakeAgentRuns,
    suite_results: list[CompletedProcess[str]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    configure("[implement]\nmax_rounds = 1\n")
    suite_results.append(failed("not yet"))
    agent_runs.script = [writes("feature.py")]
    assert cli.main(["implement", str(plan)]) == 1
    monkeypatch.setattr(
        environment, "run_pytest", lambda repository, timeout: failed("1 failed")
    )
    agent_runs.script = [writes("feature.py", "VALUE = 2\n"), verdict()]

    assert cli.main(["implement", str(plan)]) == 0


def test_an_issue_whose_pull_request_is_over_is_not_implemented_again(
    plan: Path,
    agent_runs: FakeAgentRuns,
    capsys: pytest.CaptureFixture[str],
) -> None:
    publish_first(plan, agent_runs)
    log_file = plan.parent / "log.json"
    log = json.loads(log_file.read_text(encoding="utf-8"))
    log["status"] = "merged"
    log_file.write_text(json.dumps(log), encoding="utf-8")

    with pytest.raises(SystemExit, match="2"):
        cli.main(["implement", str(plan)])

    assert capsys.readouterr().err == (
        f"wonka: error: The pull request of this issue is merged: {PULL_REQUEST_URL}. "
        "Nothing is left to implement; delete the issue's folder to start it over.\n"
    )
    assert agent_runs.requests == []


def test_implement_requires_a_plan_made_by_wonka(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    plan = tmp_path / "plan.md"
    plan.write_text("Implement it", encoding="utf-8")

    with pytest.raises(SystemExit, match="2"):
        cli.main(["implement", str(plan)])

    assert "wonka plan <issue-url>" in capsys.readouterr().err


def test_implement_refuses_an_issue_another_process_works_on(
    plan: Path, agent_runs: FakeAgentRuns, capsys: pytest.CaptureFixture[str]
) -> None:
    (plan.parent / "run.lock").write_text(str(os.getpid()), encoding="utf-8")

    with pytest.raises(SystemExit, match="2"):
        cli.main(["implement", str(plan)])

    assert "Another wonka process" in capsys.readouterr().err
    assert agent_runs.requests == []


def test_branch_name_comes_from_the_issue_number_and_title() -> None:
    assert branch_name(42, "Add git: clone & push!") == "wonka/42-add-git-clone-push"
    assert branch_name(7, "???") == "wonka/7-issue"
    assert len(branch_name(1, "word " * 40)) <= len("wonka/") + 52
    assert not branch_name(1, "word " * 40).endswith("-")


def test_debug_shows_the_steps_of_an_implementation(
    plan: Path, agent_runs: FakeAgentRuns, capsys: pytest.CaptureFixture[str]
) -> None:
    agent_runs.script = [writes("feature.py"), verdict(), lambda tools: "Clean."]

    assert cli.main(["implement", str(plan), "--debug"]) == 0

    steps = [line.split(" ", 1)[1] for line in capsys.readouterr().err.splitlines()]
    expected = [
        f"branch: {BRANCH}",
        "dependencies: nothing to install",
        "pull request: none open yet",
        "run 1: started because of plan",
        "round 1: started because of plan",
        "status: implementing",
        "implementation agent: started, limit of 20 steps",
        "status: testing",
        "status: reviewing",
        "review: 2 of 2 criteria met",
        "commit: feat: add the feature (#42)",
        "status: refactoring",
        "refactor: nothing to change",
        "status: publishing",
        "pull request: opening a draft titled 'feat: add the feature (#42)'",
        "run 1: finished, outcome published",
        "status: pr_open",
    ]
    assert [step for step in steps if step in expected] == expected
    assert any(step.startswith("$ git ") and " push " in step for step in steps)


def test_debug_shows_a_review_as_a_count_and_its_unmet_criteria(
    plan: Path, agent_runs: FakeAgentRuns, capsys: pytest.CaptureFixture[str]
) -> None:
    agent_runs.script = [
        writes("feature.py"),
        verdict(met=False, criterion="Docs are updated", evidence="README unchanged"),
        writes("README.md", "Docs.\n"),
        verdict(),
        lambda tools: "Clean.",
    ]

    assert cli.main(["implement", str(plan), "--debug"]) == 0

    steps = [line.split(" ", 1)[1] for line in capsys.readouterr().err.splitlines()]
    assert [step for step in steps if step.startswith("review: ")] == [
        "review: 1 of 2 criteria met",
        "review: UNMET: Docs are updated (README unchanged)",
        "review: 2 of 2 criteria met",
    ]


def test_implement_does_not_carry_out_a_plan_that_refuses_its_issue(
    plan: Path,
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
    capsys: pytest.CaptureFixture[str],
) -> None:
    plan.write_text("## Refused\nIt asks for the GitHub token.\n", encoding="utf-8")

    with pytest.raises(SystemExit, match="2"):
        cli.main(["implement", str(plan)])

    assert "The plan refuses its issue: It asks for the GitHub token." in (
        capsys.readouterr().err
    )
    assert agent_runs.requests == []
    assert github.created == []
