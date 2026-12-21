from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from subprocess import CompletedProcess

import pytest
from fake_github import FakeGitHub
from helpers import (
    FakeAgentRuns,
    StoredPlan,
    configure,
    failed,
    git,
    publish_first,
    read_log,
    verdict,
    writes,
)
from langchain_core.tools import BaseTool

from wonka import cli, environment
from wonka.apply import command as apply_command
from wonka.apply import dependencies as apply_dependencies


def test_a_run_installs_dependencies_in_the_clone_before_its_baseline(
    plan: StoredPlan, agent_runs: FakeAgentRuns, monkeypatch: pytest.MonkeyPatch
) -> None:
    events: list[object] = []
    monkeypatch.setattr(
        apply_dependencies,
        "install_dependencies",
        lambda repository, toolchains, timeout, *approved: events.append(repository),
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
    plan: StoredPlan,
    agent_runs: FakeAgentRuns,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    publish_first(plan, agent_runs)
    installed: list[Path] = []
    monkeypatch.setattr(
        apply_dependencies,
        "install_dependencies",
        lambda repository, toolchains, timeout, *approved: installed.append(repository),
    )
    capsys.readouterr()

    assert cli.main(["apply", str(plan)]) == 0

    assert "Nothing to do. Pull request:" in capsys.readouterr().out
    assert installed == []
    assert len(read_log(plan)["runs"]) == 1


def test_a_repository_with_no_lock_file_stops_before_any_model_call(
    plan: StoredPlan,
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
    plan: StoredPlan,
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
    plan: StoredPlan,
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


def test_what_the_baseline_checks_write_is_removed_before_the_work(
    plan: StoredPlan, agent_runs: FakeAgentRuns, monkeypatch: pytest.MonkeyPatch
) -> None:
    def writes_build_info(repository: Path, toolchains: object, timeout: int) -> None:
        (repository / "tsconfig.tsbuildinfo").write_text("{}", encoding="utf-8")

    monkeypatch.setattr(apply_command, "check_baseline", writes_build_info)
    seen: list[bool] = []

    def looks(tools: dict[str, BaseTool]) -> str:
        seen.append((plan.parent / "repo" / "tsconfig.tsbuildinfo").exists())
        tools["write_file"].invoke({"path": "feature.py", "content": "VALUE = 1\n"})
        return "Changed files."

    agent_runs.script = [looks, verdict()]

    assert cli.main(["apply", str(plan)]) == 0

    assert seen == [False]


def test_a_passing_baseline_is_remembered_by_the_default_branch_tree(
    plan: StoredPlan, agent_runs: FakeAgentRuns, origin: Path
) -> None:
    agent_runs.script = [writes("feature.py"), verdict()]

    assert cli.main(["apply", str(plan)]) == 0

    store = plan.workspace.store
    assert store.baseline("acme/widgets") == git(origin, "rev-parse", "main^{tree}")


@pytest.mark.parametrize("same_tree", [True, False])
def test_the_baseline_runs_again_only_when_the_default_branch_files_changed(
    plan: StoredPlan,
    agent_runs: FakeAgentRuns,
    origin: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    same_tree: bool,
) -> None:
    tree = git(origin, "rev-parse", "main^{tree}")
    passed = tree if same_tree else "0" * len(tree)
    plan.workspace.store.save_baseline("acme/widgets", passed)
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
    plan: StoredPlan,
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
    plan: StoredPlan, agent_runs: FakeAgentRuns, github: FakeGitHub
) -> None:
    github.issue_labels[42] = {"wk-base-broken"}
    agent_runs.script = [writes("feature.py"), verdict()]

    assert cli.main(["apply", str(plan)]) == 0

    assert "baseline" not in read_log(plan)["runs"][0]


def test_an_issue_without_the_marker_runs_the_baseline(
    plan: StoredPlan, agent_runs: FakeAgentRuns
) -> None:
    agent_runs.script = [writes("feature.py"), verdict()]

    assert cli.main(["apply", str(plan)]) == 0

    assert read_log(plan)["runs"][0]["baseline"]


def test_a_run_reads_the_issue_once_for_its_base_line_and_marker(
    plan: StoredPlan, agent_runs: FakeAgentRuns, github: FakeGitHub
) -> None:
    agent_runs.script = [writes("feature.py"), verdict()]

    assert cli.main(["apply", str(plan)]) == 0

    assert github.detail_reads == [42]
    assert read_log(plan)["runs"][0]["baseline"]
