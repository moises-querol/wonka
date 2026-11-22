from __future__ import annotations

import json
from pathlib import Path
from subprocess import CompletedProcess

import pytest
from fake_github import FakeGitHub
from helpers import (
    BRANCH,
    PULL_REQUEST_URL,
    FakeAgentRuns,
    assert_timed_in_order,
    configure,
    failed,
    fenced,
    git,
    printed,
    publish_first,
    read_log,
    verdict,
    writes,
)

from wonka import cli
from wonka.apply.review import SECURITY_CRITERION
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
