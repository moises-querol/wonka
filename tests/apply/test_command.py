from __future__ import annotations

import json
import subprocess
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from subprocess import CompletedProcess

import pytest
from helpers import (
    BRANCH,
    ISSUE_URL,
    PULL_REQUEST_URL,
    FakeAgentRuns,
    FakeGitHub,
    assert_timed_in_order,
    configure,
    failed,
    fenced,
    git,
    printed,
    publish_first,
    read_log,
    steps,
    verdict,
    writes,
)

from wonka import cli, environment
from wonka.apply import command as apply_command
from wonka.apply import rounds
from wonka.apply.command import branch_name
from wonka.apply.review import SECURITY_CRITERION
from wonka.git import Check, Comment, GitError, PullRequestFile
from wonka.sandbox import SandboxError
from wonka.toolchain import PYTHON_IMAGE
from wonka.workspace.issue import IssueWorkspace


def test_first_run_publishes_a_pull_request(
    plan: Path,
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
    origin: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    agent_runs.script = [writes("feature.py"), verdict()]

    assert cli.main(["apply", str(plan)]) == 0

    assert printed(capsys.readouterr().out) == [PULL_REQUEST_URL]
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
    assert {key: entry["tests"][key] for key in ("exit_code", "output_tail")} == {
        "exit_code": 0,
        "output_tail": "",
    }
    assert entry["review"]["passed"] is True
    assert_timed_in_order(
        run["baseline"],
        entry,
        entry["tests"],
        entry["review"],
        *run["model_calls"],
        run["refactor"],
    )


def test_a_run_records_the_planned_profile_of_the_plan_it_applies(
    plan: Path, agent_runs: FakeAgentRuns
) -> None:
    plan.write_text(
        "# Generated plan\n"
        "\n"
        "## Steps\n"
        "1. Create `src/wonka/work/feature.py`.\n"
        "2. Change `docs/guide.md`.\n"
        "\n"
        "## Category\n"
        "feat, S\n",
        encoding="utf-8",
    )
    agent_runs.script = [writes("src/wonka/work/feature.py"), verdict()]

    assert cli.main(["apply", str(plan)]) == 0

    log = read_log(plan)
    (run,) = log["runs"]
    assert run.get("planned") == {
        "plan_sha256": log["plan_sha256"],
        "type": "feat",
        "size": "S",
        "steps": 2,
        "named": ["docs/guide.md", "src/wonka/work/feature.py"],
        "created": ["src/wonka/work/feature.py"],
        "modules": ["src/wonka/work/"],
        "documentation": True,
    }
    assert len(log["plan_sha256"]) == 64


def test_an_enterprise_plan_resumes_through_its_stored_host_url(
    plan: Path,
    agent_runs: FakeAgentRuns,
) -> None:
    log_path = plan.parent / "log.json"
    log = json.loads(log_path.read_text(encoding="utf-8"))
    log["issue"]["url"] = "https://ghe.example.com/acme/widgets/issues/42"
    log_path.write_text(json.dumps(log), encoding="utf-8")
    agent_runs.script = [writes("feature.py"), verdict()]
    configure('[github]\nurl = "https://ghe.example.com"\n')

    assert cli.main(["apply", str(plan)]) == 0

    assert read_log(plan)["status"] == "pr_open"


def test_commits_use_the_configured_email_domain(
    plan: Path, agent_runs: FakeAgentRuns, origin: Path
) -> None:
    configure('[github]\ncommit_email_domain = "acme.com"\n')
    agent_runs.script = [writes("feature.py"), verdict()]

    assert cli.main(["apply", str(plan)]) == 0

    assert git(origin, "log", "-1", "--format=%an <%ae> / %cn <%ce>", BRANCH) == (
        "wonka[bot] <wonka-bot@acme.com> / wonka[bot] <wonka-bot@acme.com>"
    )


def test_calling_again_without_news_starts_no_run_but_marks_the_draft_ready(
    plan: Path,
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
    capsys: pytest.CaptureFixture[str],
) -> None:
    publish_first(plan, agent_runs)
    github.checks_ran_on(read_log(plan)["head_commit"])
    capsys.readouterr()

    assert cli.main(["apply", str(plan)]) == 0

    assert capsys.readouterr().out.strip() == (
        "Its last run was clean; marked the pull request ready for review.\n"
        f"Nothing to do. Pull request: {PULL_REQUEST_URL}"
    )
    assert agent_runs.requests == []
    assert [name for name, _ in agent_runs.model.calls] == ["pull_request.md"]
    log = read_log(plan)
    assert len(log["runs"]) == 1
    assert log["last_step"]["step"] == "pr_open"
    assert log["last_step"]["finished_at"]
    assert len(github.created) == 1
    assert github.drafts == [False]


def test_running_out_of_rounds_fails_without_publishing_then_resumes(
    plan: Path,
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
    suite_results: list[CompletedProcess[str]],
    origin: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    configure("[apply]\nmax_rounds = 2\n")
    suite_results.extend([failed("first failure"), failed("second failure")])
    agent_runs.script = [writes("feature.py"), writes("feature.py", "VALUE = 2\n")]

    assert cli.main(["apply", str(plan)]) == 1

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

    assert cli.main(["apply", str(plan)]) == 0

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

    assert cli.main(["apply", str(plan)]) == 0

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

    assert cli.main(["apply", str(plan)]) == 0

    assert read_log(plan)["branch"] == "wonka/42-old-title"
    assert github.created[0]["branch"] == "wonka/42-old-title"
    assert git(origin, "show", "wonka/42-old-title:remote.py") == "REMOTE = 1"
    assert git(origin, "show", "wonka/42-old-title:feature.py") == "VALUE = 1"


def test_a_branch_outside_the_prefix_is_left_to_its_owner(
    plan: Path,
    agent_runs: FakeAgentRuns,
    origin: Path,
    push_to_origin: Callable[..., None],
) -> None:
    git(origin, "branch", "42-someones-work", "main")
    push_to_origin("theirs.py", "THEIRS = 1\n", branch="42-someones-work")
    theirs = git(origin, "rev-parse", "42-someones-work")
    agent_runs.script = [writes("feature.py"), verdict()]

    assert cli.main(["apply", str(plan)]) == 0

    assert read_log(plan)["branch"] == BRANCH
    assert git(origin, "rev-parse", "42-someones-work") == theirs
    assert "theirs.py" not in git(origin, "ls-tree", "--name-only", BRANCH)


def test_the_prefix_of_new_branches_can_be_configured(
    plan: Path,
    agent_runs: FakeAgentRuns,
    origin: Path,
) -> None:
    configure('[github]\nbranch_prefix = "bot/"\n')
    agent_runs.script = [writes("feature.py"), verdict()]

    assert cli.main(["apply", str(plan)]) == 0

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

    assert cli.main(["apply", str(plan)]) == 0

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
    github.checks_ran_on(read_log(plan)["head_commit"])
    push_to_origin("upstream.py", "UPSTREAM = 1\n")
    clone = plan.parent / "repo"
    with pytest.raises(subprocess.CalledProcessError):
        git(clone, "rebase", "--exec", "false", "HEAD~1")
    capsys.readouterr()

    assert cli.main(["apply", str(plan)]) == 0

    assert not (clone / ".git" / "rebase-merge").exists()
    assert git(clone, "branch", "--show-current") == BRANCH
    assert (clone / "upstream.py").is_file()
    assert "Nothing to do. Pull request:" in capsys.readouterr().out


def failed_process(arguments: list[str]) -> CompletedProcess[str]:
    return CompletedProcess(arguments, 3, "broke\n", "")


def test_a_run_records_each_process_that_ran_the_clones_code(
    plan: Path,
    agent_runs: FakeAgentRuns,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        environment.sandbox,
        "run_program",
        lambda repository, image, command, timeout, **kwargs: failed_process(command),
    )
    monkeypatch.setattr(
        apply_command,
        "install_dependencies",
        lambda repository, toolchains, timeout: environment.run_program(
            repository, toolchains[0], ["make", "install"], timeout
        ),
    )
    agent_runs.script = [writes("feature.py"), verdict()]

    assert cli.main(["apply", str(plan)]) == 0

    log = read_log(plan)
    (step,) = log["code_steps"]
    assert step["step"] == "program"
    assert step["image"] == PYTHON_IMAGE
    assert step["exit_code"] == 3
    assert step["output_tail"] == "broke\n"
    assert step["timed_out"] is False
    assert step["started_at"] < step["finished_at"]


def test_a_failed_install_is_the_last_step_though_no_run_has_started(
    plan: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fails(repository: Path, toolchain: object, timeout: int) -> None:
        raise ValueError("uv sync failed: no solution")

    monkeypatch.setattr(apply_command, "install_dependencies", fails)

    with pytest.raises(SystemExit):
        cli.main(["apply", str(plan)])

    log = read_log(plan)
    assert log["runs"] == []
    assert log["last_step"]["step"] == "install"
    assert log["last_step"]["error"] == "uv sync failed: no solution"
    assert log["last_step"]["finished_at"]


def test_a_step_a_process_dies_in_stays_open_in_the_log(
    plan: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def dies(repository: Path, toolchain: object, timeout: int) -> None:
        last_step = read_log(plan)["last_step"]
        assert last_step["step"] == "install"
        assert "finished_at" not in last_step
        raise KeyboardInterrupt

    monkeypatch.setattr(apply_command, "install_dependencies", dies)

    with pytest.raises(SystemExit):
        cli.main(["apply", str(plan)])

    assert "finished_at" not in read_log(plan)["last_step"]


def test_a_failed_commit_stays_the_last_step_after_the_run_ends(
    plan: Path, agent_runs: FakeAgentRuns, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fails(*args: object) -> None:
        raise ValueError("cannot commit")

    monkeypatch.setattr(apply_command, "commit_work", fails)
    agent_runs.script = [writes("feature.py"), verdict()]

    with pytest.raises(SystemExit):
        cli.main(["apply", str(plan)])

    log = read_log(plan)
    assert log["status"] == "failed"
    assert log["last_step"]["step"] == "commit"
    assert log["last_step"]["error"] == "cannot commit"


def test_no_saved_test_output_or_error_keeps_a_password(
    plan: Path,
    agent_runs: FakeAgentRuns,
    suite_results: list[CompletedProcess[str]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    suite_results.append(CompletedProcess([], 1, "x" * 9000 + " password=hunter2", ""))

    def fails(*args: object) -> None:
        raise ValueError("push to https://bot:hunter2@example.com failed")

    monkeypatch.setattr(apply_command, "commit_work", fails)
    agent_runs.script = [writes("feature.py"), writes("other.py"), verdict()]

    with pytest.raises(SystemExit):
        cli.main(["apply", str(plan)])

    saved = plan.parent.joinpath("log.json").read_text(encoding="utf-8")
    assert "hunter2" not in saved
    log = read_log(plan)
    (tests,) = [entry["tests"] for entry in log["runs"][0]["rounds"][:1]]
    assert tests["output_tail"].endswith("password=<redacted>")
    assert len(tests["output_tail"]) == 4000


def test_a_published_run_ends_with_its_status_as_the_last_step(
    plan: Path, agent_runs: FakeAgentRuns
) -> None:
    agent_runs.script = [writes("feature.py"), verdict()]

    assert cli.main(["apply", str(plan)]) == 0

    log = read_log(plan)
    assert log["last_step"]["step"] == log["status"] == "pr_open"
    assert log["last_step"]["finished_at"]
    assert "error" not in log["last_step"]


def test_an_error_in_a_round_stays_on_the_phase_it_happened_in(
    plan: Path, agent_runs: FakeAgentRuns, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fails(repository: Path, toolchain: object, test: str, timeout: int) -> None:
        raise SandboxError("podman could not run the image")

    monkeypatch.setattr(rounds, "run_test_suite", fails)
    agent_runs.script = [writes("feature.py")]

    with pytest.raises(SystemExit):
        cli.main(["apply", str(plan)])

    log = read_log(plan)
    assert log["status"] == "failed"
    assert log["last_step"]["step"] == "testing"
    assert log["last_step"]["error"] == "podman could not run the image"
    assert log["last_step"]["finished_at"]


def test_the_error_of_an_earlier_call_is_gone_once_a_later_one_finishes(
    plan: Path, agent_runs: FakeAgentRuns, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fails(repository: Path, toolchain: object, timeout: int) -> None:
        raise ValueError("uv sync failed")

    with monkeypatch.context() as patch:
        patch.setattr(apply_command, "install_dependencies", fails)
        with pytest.raises(SystemExit):
            cli.main(["apply", str(plan)])
    agent_runs.script = [writes("feature.py"), verdict()]

    assert cli.main(["apply", str(plan)]) == 0

    last_step = read_log(plan)["last_step"]
    assert last_step["step"] == "pr_open"
    assert "error" not in last_step


def test_a_run_installs_dependencies_in_the_clone_before_its_baseline(
    plan: Path, agent_runs: FakeAgentRuns, monkeypatch: pytest.MonkeyPatch
) -> None:
    events: list[object] = []
    monkeypatch.setattr(
        apply_command,
        "install_dependencies",
        lambda repository, toolchains, timeout: events.append(repository),
    )
    monkeypatch.setattr(
        apply_command,
        "check_baseline",
        lambda repository, toolchains, timeout: events.append("baseline"),
    )
    agent_runs.script = [writes("feature.py"), verdict()]

    cli.main(["apply", str(plan)])

    assert events == [plan.parent / "repo", "baseline"]


def test_a_call_with_nothing_to_do_installs_nothing(
    plan: Path,
    agent_runs: FakeAgentRuns,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    publish_first(plan, agent_runs)
    installed: list[Path] = []
    monkeypatch.setattr(
        apply_command,
        "install_dependencies",
        lambda repository, toolchains, timeout: installed.append(repository),
    )
    capsys.readouterr()

    assert cli.main(["apply", str(plan)]) == 0

    assert "Nothing to do. Pull request:" in capsys.readouterr().out
    assert installed == []
    assert len(read_log(plan)["runs"]) == 1


def test_a_repository_with_no_lock_file_stops_before_any_model_call(
    plan: Path,
    agent_runs: FakeAgentRuns,
    capsys: pytest.CaptureFixture[str],
    push_to_origin: Callable[..., None],
) -> None:
    push_to_origin("uv.lock", None)
    agent_runs.model.calls.clear()

    with pytest.raises(SystemExit):
        cli.main(["apply", str(plan)])

    assert '[repositories."acme/widgets"]' in capsys.readouterr().err
    assert agent_runs.requests == []
    assert agent_runs.model.calls == []
    assert read_log(plan)["runs"] == []


def test_commands_without_an_image_stop_before_any_model_call(
    plan: Path,
    agent_runs: FakeAgentRuns,
    capsys: pytest.CaptureFixture[str],
    push_to_origin: Callable[..., None],
) -> None:
    push_to_origin("uv.lock", None)
    configure('[repositories."acme/widgets"]\ninstall = "make"\ntest = "make test"\n')
    agent_runs.model.calls.clear()

    with pytest.raises(SystemExit):
        cli.main(["apply", str(plan)])

    assert "set image there too" in capsys.readouterr().err
    assert agent_runs.requests == []
    assert agent_runs.model.calls == []
    assert read_log(plan)["runs"] == []


def test_tests_that_fail_before_any_change_stop_the_run_before_it_starts(
    plan: Path,
    agent_runs: FakeAgentRuns,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(
        environment,
        "run_pytest",
        lambda repository, toolchain, test, timeout: failed("1 failed"),
    )

    with pytest.raises(SystemExit, match="2"):
        cli.main(["apply", str(plan)])

    assert "fail before any change" in capsys.readouterr().err
    assert agent_runs.requests == []
    log = read_log(plan)
    assert log["runs"] == []
    assert log["last_step"]["step"] == "baseline"
    assert "1 failed" in log["last_step"]["error"]


def test_a_passing_baseline_is_remembered_by_the_default_branch_tree(
    plan: Path, agent_runs: FakeAgentRuns, origin: Path
) -> None:
    agent_runs.script = [writes("feature.py"), verdict()]

    assert cli.main(["apply", str(plan)]) == 0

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
        environment,
        "run_pytest",
        lambda repository, toolchain, test, timeout: failed("1 failed"),
    )
    agent_runs.script = [writes("feature.py"), verdict()]

    if same_tree:
        assert cli.main(["apply", str(plan)]) == 0
        assert "baseline" not in read_log(plan)["runs"][0]
    else:
        with pytest.raises(SystemExit, match="2"):
            cli.main(["apply", str(plan)])
        assert "fail before any change" in capsys.readouterr().err
        assert agent_runs.requests == []


def test_work_in_progress_is_not_tested_as_a_baseline(
    plan: Path,
    agent_runs: FakeAgentRuns,
    suite_results: list[CompletedProcess[str]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    configure("[apply]\nmax_rounds = 1\n")
    suite_results.append(failed("not yet"))
    agent_runs.script = [writes("feature.py")]
    assert cli.main(["apply", str(plan)]) == 1
    monkeypatch.setattr(
        environment, "run_pytest", lambda repository, timeout: failed("1 failed")
    )
    agent_runs.script = [writes("feature.py", "VALUE = 2\n"), verdict()]

    assert cli.main(["apply", str(plan)]) == 0


def test_an_issue_marked_base_broken_skips_the_baseline(
    plan: Path, agent_runs: FakeAgentRuns, github: FakeGitHub
) -> None:
    github.issue_labels[42] = {"wk-base-broken"}
    agent_runs.script = [writes("feature.py"), verdict()]

    assert cli.main(["apply", str(plan)]) == 0

    assert "baseline" not in read_log(plan)["runs"][0]


def test_an_issue_without_the_marker_runs_the_baseline(
    plan: Path, agent_runs: FakeAgentRuns
) -> None:
    agent_runs.script = [writes("feature.py"), verdict()]

    assert cli.main(["apply", str(plan)]) == 0

    assert read_log(plan)["runs"][0]["baseline"]


def test_a_merged_pull_request_is_a_successful_terminal_outcome(
    plan: Path,
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    publish_first(plan, agent_runs)
    agent_runs.model.calls.clear()
    github.pull_request_states[7] = "merged"
    github.pull_request_file_list = (
        PullRequestFile("src/wonka/work/feature.py", "added", 40, 0),
    )
    monkeypatch.setattr(
        apply_command,
        "_prepare_repository",
        lambda *args: pytest.fail("a merged pull request must not open a clone"),
    )
    capsys.readouterr()

    assert cli.main(["apply", str(plan)]) == 0

    assert printed(capsys.readouterr().out) == [
        f"Closed the issue, which the merge left open: {ISSUE_URL}",
        f"Pull request merged: {PULL_REQUEST_URL}. Nothing more to do.",
    ]
    assert github.closed_issue_numbers == [42]
    log = read_log(plan)
    assert log["status"] == "merged"
    assert log["issue_closed"] is True
    assert log["merged"] == {
        "changed": ["src/wonka/work/feature.py"],
        "added": ["src/wonka/work/feature.py"],
        "modules": ["src/wonka/work/"],
        "documentation": False,
        "additions": 40,
        "deletions": 0,
    }
    assert github.state_lookups == [("acme/widgets", 7)]
    assert github.file_lookups == [("acme/widgets", 7)]
    assert agent_runs.requests == []
    assert agent_runs.model.calls == []
    assert github.checked_commits == []
    assert len(github.created) == 1
    assert github.replies == []
    assert git(plan.parent / "repo", "status", "--porcelain") == ""


def test_a_recorded_merged_pull_request_needs_no_github_activity(
    plan: Path,
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    publish_first(plan, agent_runs)
    log_file = plan.parent / "log.json"
    log = json.loads(log_file.read_text(encoding="utf-8"))
    log["status"] = "merged"
    log["issue_closed"] = True
    log_file.write_text(json.dumps(log), encoding="utf-8")
    agent_runs.model.calls.clear()
    monkeypatch.setattr(
        apply_command,
        "_prepare_repository",
        lambda *args: pytest.fail("a merged pull request must not open a clone"),
    )
    capsys.readouterr()

    assert cli.main(["apply", str(plan)]) == 0

    assert printed(capsys.readouterr().out) == [
        f"Pull request merged: {PULL_REQUEST_URL}. Nothing more to do."
    ]
    assert github.closed_issue_numbers == []
    assert github.state_lookups == []
    assert github.file_lookups == []
    assert github.checked_commits == []
    assert len(github.created) == 1
    assert github.replies == []
    assert agent_runs.requests == []
    assert agent_runs.model.calls == []


def _merged_and_recorded(
    plan: Path, agent_runs: FakeAgentRuns, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Publish, then record the pull request as merged, as Wonka's own merge does."""
    publish_first(plan, agent_runs)
    log_file = plan.parent / "log.json"
    log = json.loads(log_file.read_text(encoding="utf-8"))
    log["status"] = "merged"
    log_file.write_text(json.dumps(log), encoding="utf-8")
    monkeypatch.setattr(
        apply_command,
        "_prepare_repository",
        lambda *args: pytest.fail("a merged pull request must not open a clone"),
    )


def test_an_issue_github_closed_after_the_merge_is_left_alone(
    plan: Path,
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _merged_and_recorded(plan, agent_runs, monkeypatch)
    github.diagnostic_issue = replace(github.diagnostic_issue, open=False)
    capsys.readouterr()

    assert cli.main(["apply", str(plan)]) == 0

    assert printed(capsys.readouterr().out) == [
        f"Pull request merged: {PULL_REQUEST_URL}. Nothing more to do."
    ]
    assert github.closed_issue_numbers == []
    assert read_log(plan)["issue_closed"] is True


def test_an_issue_reopened_after_wonka_closed_it_stays_open(
    plan: Path,
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _merged_and_recorded(plan, agent_runs, monkeypatch)

    assert cli.main(["apply", str(plan)]) == 0
    assert cli.main(["apply", str(plan)]) == 0

    assert github.closed_issue_numbers == [42]


def test_a_failed_issue_read_after_a_merge_is_printed_and_retried(
    plan: Path,
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _merged_and_recorded(plan, agent_runs, monkeypatch)
    github.read_failures["issue"] = GitError("gh failed: HTTP 502")
    capsys.readouterr()

    assert cli.main(["apply", str(plan)]) == 0

    assert "Could not close the issue" in capsys.readouterr().err
    assert "issue_closed" not in read_log(plan)

    del github.read_failures["issue"]

    assert cli.main(["apply", str(plan)]) == 0

    assert github.closed_issue_numbers == [42]


def test_a_failed_files_read_of_a_merge_is_printed_and_retried_by_a_later_apply(
    plan: Path,
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    publish_first(plan, agent_runs)
    github.pull_request_states[7] = "merged"
    github.file_error = GitError("gh failed: HTTP 403")
    monkeypatch.setattr(
        apply_command,
        "_prepare_repository",
        lambda *args: pytest.fail("a merged pull request must not open a clone"),
    )
    capsys.readouterr()

    assert cli.main(["apply", str(plan)]) == 0

    assert "could not read the merged pull request's files" in capsys.readouterr().err
    log = read_log(plan)
    assert log["status"] == "pr_open"
    assert "merged" not in log

    github.file_error = None
    github.pull_request_file_list = (PullRequestFile("feature.py", "added", 2, 0),)

    assert cli.main(["apply", str(plan)]) == 0

    log = read_log(plan)
    assert log["status"] == "merged"
    assert log["merged"]["changed"] == ["feature.py"]
    assert github.file_lookups == [("acme/widgets", 7)] * 2


def test_a_closed_pull_request_stops_without_examining_new_work(
    plan: Path,
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
    origin: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    publish_first(plan, agent_runs)
    head = git(origin, "rev-parse", BRANCH)
    plan.write_text("# Generated plan\n\nAn edited plan.\n", encoding="utf-8")
    github.comments = [
        Comment(3, "conversation", "maintainer", "OWNER", "Rename it.", "new")
    ]
    github.pull_request_states[7] = "closed"
    agent_runs.model.calls.clear()
    monkeypatch.setattr(
        apply_command,
        "_prepare_repository",
        lambda *args: pytest.fail("a closed pull request must not open a clone"),
    )
    capsys.readouterr()

    assert cli.main(["apply", str(plan)]) == 0

    (line,) = printed(capsys.readouterr().out)
    assert PULL_REQUEST_URL in line
    assert "closed without merging" in line
    assert "Reopen it on GitHub to continue" in line
    assert "delete the issue's folder and branch to start over" in line
    assert read_log(plan)["status"] == "closed"
    assert github.state_lookups == [("acme/widgets", 7)]
    assert agent_runs.requests == []
    assert agent_runs.model.calls == []
    assert github.checked_commits == []
    assert len(github.created) == 1
    assert github.replies == []
    assert git(origin, "rev-parse", BRANCH) == head

    assert cli.main(["apply", str(plan)]) == 0

    assert github.state_lookups == [("acme/widgets", 7)] * 2


@pytest.mark.parametrize("cleaned", [False, True])
@pytest.mark.parametrize("trigger", ["pr_comments", "ci_failures", "plan_updated"])
def test_a_reopened_pull_request_resumes_on_the_same_branch(
    plan: Path,
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
    origin: Path,
    capsys: pytest.CaptureFixture[str],
    cleaned: bool,
    trigger: str,
) -> None:
    publish_first(plan, agent_runs)
    head = git(origin, "rev-parse", BRANCH)
    github.pull_request_states[7] = "closed"
    assert cli.main(["apply", str(plan)]) == 0
    if cleaned:
        assert cli.main(["clean"]) == 0
        assert not (plan.parent / "repo").exists()
    github.pull_request_states[7] = "open"
    github.checks_ran_on(head)
    if trigger == "pr_comments":
        github.comments = [
            Comment(3, "conversation", "maintainer", "OWNER", "Rename it.", "new")
        ]
        name = "renamed.py"
    elif trigger == "ci_failures":
        github.check_runs = [Check(1, "tests", "completed", "failure")]
        name = "fixed.py"
    else:
        plan.write_text("# Generated plan\n\nAn edited plan.\n", encoding="utf-8")
        name = "docs.md"
    agent_runs.script = [writes(name), verdict(), lambda tools: "Clean."]
    capsys.readouterr()

    assert cli.main(["apply", str(plan)]) == 0

    assert (plan.parent / "repo").is_dir()
    assert read_log(plan)["runs"][-1]["trigger"] == trigger
    assert len(github.created) == 1
    assert git(origin, "show", f"{BRANCH}:{name}")
    assert capsys.readouterr().out.splitlines()[-1] == PULL_REQUEST_URL


def test_an_issue_without_a_pull_request_makes_no_state_lookup(
    plan: Path, agent_runs: FakeAgentRuns, github: FakeGitHub
) -> None:
    agent_runs.script = [writes("feature.py"), verdict(), lambda tools: "Clean."]

    assert cli.main(["apply", str(plan)]) == 0

    assert github.state_lookups == []
    assert read_log(plan)["status"] == "pr_open"


def test_apply_requires_a_plan_made_by_wonka(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    plan = tmp_path / "plan.md"
    plan.write_text("Implement it", encoding="utf-8")

    with pytest.raises(SystemExit, match="2"):
        cli.main(["apply", str(plan)])

    assert "wonka plan <issue-url>" in capsys.readouterr().err


def test_apply_refuses_an_issue_another_process_works_on(
    plan: Path, agent_runs: FakeAgentRuns, capsys: pytest.CaptureFixture[str]
) -> None:
    with IssueWorkspace(plan.parent).lock(), pytest.raises(SystemExit, match="2"):
        cli.main(["apply", str(plan)])

    assert "Another wonka process" in capsys.readouterr().err
    assert agent_runs.requests == []


def test_branch_name_comes_from_the_issue_number_and_title() -> None:
    assert (
        branch_name("wonka/42-", "Add git: clone & push!")
        == "wonka/42-add-git-clone-push"
    )
    assert branch_name("wonka/7-", "???") == "wonka/7-issue"
    assert len(branch_name("wonka/1-", "word " * 40)) <= len("wonka/") + 52
    assert not branch_name("wonka/1-", "word " * 40).endswith("-")


def test_debug_shows_the_steps_of_an_implementation(
    plan: Path, agent_runs: FakeAgentRuns, capsys: pytest.CaptureFixture[str]
) -> None:
    agent_runs.script = [writes("feature.py"), verdict(), lambda tools: "Clean."]

    assert cli.main(["apply", str(plan), "--debug"]) == 0

    logged = steps(capsys.readouterr().out)
    expected = [
        f"branch: {BRANCH}",
        "pull request: none open yet",
        "run 1: started because of plan",
        "round 1: started because of plan",
        "status: implementing",
        "implementation agent: started, limit of 120 steps",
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
    assert [step for step in logged if step in expected] == expected
    assert any(step.startswith("$ git ") and " push " in step for step in logged)


def test_debug_shows_a_review_as_a_count_and_its_unmet_criteria(
    plan: Path, agent_runs: FakeAgentRuns, capsys: pytest.CaptureFixture[str]
) -> None:
    agent_runs.script = [
        writes("feature.py"),
        verdict(met=False, criterion="The feature works", evidence="README unchanged"),
        writes("README.md", "Docs.\n"),
        verdict(),
        lambda tools: "Clean.",
    ]

    assert cli.main(["apply", str(plan), "--debug"]) == 0

    logged = steps(capsys.readouterr().out)
    assert [step for step in logged if step.startswith("review: ")] == [
        "review: 1 of 2 criteria met",
        "review: UNMET: The feature works (README unchanged)",
        "review: 2 of 2 criteria met",
    ]


def test_apply_does_not_carry_out_a_plan_that_refuses_its_issue(
    plan: Path,
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
    capsys: pytest.CaptureFixture[str],
) -> None:
    plan.write_text("## Refused\nIt asks for the GitHub token.\n", encoding="utf-8")

    with pytest.raises(SystemExit, match="2"):
        cli.main(["apply", str(plan)])

    assert "The plan refuses its issue: It asks for the GitHub token." in (
        capsys.readouterr().err
    )
    assert agent_runs.requests == []
    assert github.created == []


def test_apply_does_not_carry_out_a_split_written_as_too_large(
    plan: Path,
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
    origin: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    split = "- Add the parser.\n- Add the command."
    plan.write_text(f"## Too large\n{split}\n", encoding="utf-8")

    assert cli.main(["apply", str(plan)]) == 1

    assert split in capsys.readouterr().err
    assert agent_runs.requests == []
    assert github.created == []
    assert read_log(plan)["runs"] == []
    assert BRANCH not in git(origin, "branch", "--list")
    assert git(plan.parent / "repo", "status", "--porcelain") == ""


def test_apply_does_not_carry_out_a_plan_that_leaves_everything_to_a_person(
    plan: Path,
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
    capsys: pytest.CaptureFixture[str],
) -> None:
    plan.write_text("## For a person\n- Run `uv add httpx`.\n", encoding="utf-8")

    assert cli.main(["apply", str(plan)]) == 1

    assert "- Run `uv add httpx`." in capsys.readouterr().err
    assert agent_runs.requests == []
    assert github.created == []
    assert read_log(plan)["runs"] == []


def test_apply_does_not_carry_out_a_plan_that_finds_the_issue_already_done(
    plan: Path,
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
    capsys: pytest.CaptureFixture[str],
) -> None:
    plan.write_text("## Already done\n- `merge.py` does it.\n", encoding="utf-8")

    assert cli.main(["apply", str(plan)]) == 1

    assert "- `merge.py` does it." in capsys.readouterr().err
    assert agent_runs.requests == []
    assert github.created == []
    assert github.closed_issue_numbers == []
    assert read_log(plan)["runs"] == []


def test_an_interrupted_run_is_logged_and_stops_without_a_traceback(
    plan: Path, agent_runs: FakeAgentRuns, capsys: pytest.CaptureFixture[str]
) -> None:
    def interrupt(tools: object) -> str:
        raise KeyboardInterrupt

    agent_runs.script = [interrupt]

    with pytest.raises(SystemExit, match="130"):
        cli.main(["apply", str(plan)])

    assert capsys.readouterr().err == (
        "wonka: interrupted. Run the same command again to continue.\n"
    )
    log = read_log(plan)
    assert log["status"] == "planned"
    assert log["runs"][0]["outcome"] == "interrupted"
    assert "error" not in log["runs"][0]
    assert not (plan.parent / "run.lock").exists()


def test_a_run_the_budget_stopped_resumes_on_an_open_pull_request(
    plan: Path,
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
) -> None:
    agent_runs.script = [writes("feature.py"), verdict(), lambda tools: "Clean."]
    assert cli.main(["apply", str(plan)]) == 0
    workspace = IssueWorkspace(plan.parent)
    log = read_log(plan)
    log["runs"][-1]["outcome"] = "budget"
    workspace.write_log(log)
    agent_runs.forget()
    agent_runs.script = [writes("more.py"), verdict(), lambda tools: "Clean."]

    assert cli.main(["apply", str(plan)]) == 0

    assert read_log(plan)["runs"][-1]["trigger"] == "resume"
