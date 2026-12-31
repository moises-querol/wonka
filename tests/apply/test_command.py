from __future__ import annotations

import json
from pathlib import Path
from subprocess import CompletedProcess

import pytest
from fake_github import FakeForge, FakeGitHub
from helpers import (
    BRANCH,
    PULL_REQUEST_URL,
    FakeAgentRuns,
    StoredPlan,
    assert_timed_in_order,
    configure,
    failed,
    fenced,
    git,
    printed,
    publish_first,
    read_log,
    verdict,
    write_log,
    writes,
)

from wonka import cli
from wonka.apply import command as apply_command
from wonka.apply.review import STANDING_CRITERIA
from wonka.git import (
    Comment,
    GitError,
    MergeQueueState,
    PullRequestFile,
    QueueRemoval,
)
from wonka.plan import command as plan_command


def test_first_run_publishes_a_pull_request(
    plan: StoredPlan,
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
    assert read_log(plan)["runs"][0]["rounds"][0]["report"] == "Changed files."
    assert not plan.workspace.store.held(plan.workspace.issue)
    log = read_log(plan)
    assert log["status"] == "pr_open"
    assert log["branch"] == BRANCH
    assert log["head_commit"] == commit
    assert log["pull_request"] == {"number": 7, "url": PULL_REQUEST_URL}
    assert log["criteria"] == [
        {"criterion": "The feature works", "met": True, "evidence": "tests cover it"},
        *(
            {"criterion": standing, "met": True, "evidence": "none is broken"}
            for standing in STANDING_CRITERIA
        ),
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


def test_one_fake_forge_drives_a_plan_and_an_apply_without_gh(
    planned_issue: str,
    github: FakeForge,
    agent_runs: FakeAgentRuns,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(plan_command, "forge", lambda: github)

    assert cli.main(["plan", planned_issue]) == 0

    assert 42 in github.detail_reads
    agent_runs.forget()
    capsys.readouterr()
    agent_runs.script = [writes("feature.py"), verdict()]

    assert cli.main(["apply", planned_issue]) == 0

    assert github.created[0]["title"] == "feat: add the feature (#42)"
    assert github.pull_request is not None


def test_a_run_records_the_planned_profile_of_the_plan_it_applies(
    plan: StoredPlan, agent_runs: FakeAgentRuns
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


def test_an_enterprise_plan_resumes_through_its_stored_host_url(
    plan: StoredPlan,
    agent_runs: FakeAgentRuns,
) -> None:
    log = read_log(plan.parent)
    text = plan.read_text()
    log["issue"]["url"] = "https://ghe.example.com/acme/widgets/issues/42"
    agent_runs.script = [writes("feature.py"), verdict()]
    configure('[github]\nurl = "https://ghe.example.com"\n')
    # The store keeps the issues of the configured host.
    write_log(plan.parent, log)
    plan.write_text(text)

    assert cli.main(["apply", log["issue"]["url"]]) == 0

    assert read_log(plan)["status"] == "pr_open"


def test_commits_use_the_configured_email_domain(
    plan: StoredPlan, agent_runs: FakeAgentRuns, origin: Path
) -> None:
    configure('[github]\ncommit_email_domain = "acme.com"\n')
    agent_runs.script = [writes("feature.py"), verdict()]

    assert cli.main(["apply", str(plan)]) == 0

    assert git(origin, "log", "-1", "--format=%an <%ae> / %cn <%ce>", BRANCH) == (
        "wonka[bot] <wonka-bot@acme.com> / wonka[bot] <wonka-bot@acme.com>"
    )


def test_calling_again_without_news_starts_no_run_but_marks_the_draft_ready(
    plan: StoredPlan,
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
        f"Waiting for review: {PULL_REQUEST_URL}"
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
    plan: StoredPlan,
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


OLD = "2020-01-01T00:00:00+00:00"


def _checked_long_ago(plan: StoredPlan) -> None:
    log = read_log(plan)
    log["updated_at"] = OLD
    write_log(plan, log)


def test_a_call_with_nothing_to_do_keeps_when_the_issue_last_progressed(
    plan: StoredPlan, agent_runs: FakeAgentRuns, github: FakeGitHub
) -> None:
    publish_first(plan, agent_runs)
    github.checks_ran_on(read_log(plan)["head_commit"])
    assert cli.main(["apply", str(plan)]) == 0
    _checked_long_ago(plan)

    assert cli.main(["apply", str(plan)]) == 0

    log = read_log(plan)
    assert len(log["runs"]) == 1
    assert log["updated_at"] == OLD


def test_an_edited_plan_is_applied_to_the_existing_pull_request(
    plan: StoredPlan, agent_runs: FakeAgentRuns, github: FakeGitHub, origin: Path
) -> None:
    publish_first(plan, agent_runs)
    _checked_long_ago(plan)
    plan.write_text("# Generated plan\n\nAlso add docs.\n", encoding="utf-8")
    agent_runs.script = [writes("README.md", "# Docs\n"), verdict()]

    assert cli.main(["apply", str(plan)]) == 0

    assert read_log(plan)["updated_at"] > OLD
    assert agent_runs.requests[0].startswith("The plan changed after the work")
    assert "Also add docs." in agent_runs.requests[0]
    assert git(origin, "log", "-1", "--format=%s", BRANCH) == (
        "feat: update implementation (#42)"
    )
    assert len(github.created) == 1
    assert read_log(plan)["runs"][1]["trigger"] == "plan_updated"


def test_an_interrupted_run_is_logged_and_stops_without_a_traceback(
    plan: StoredPlan, agent_runs: FakeAgentRuns, capsys: pytest.CaptureFixture[str]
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
    assert not plan.workspace.store.held(plan.workspace.issue)


def test_a_run_the_budget_stopped_resumes_on_an_open_pull_request(
    plan: StoredPlan,
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
) -> None:
    agent_runs.script = [writes("feature.py"), verdict(), lambda tools: "Clean."]
    assert cli.main(["apply", str(plan)]) == 0
    workspace = plan.workspace
    log = read_log(plan)
    log["runs"][-1]["outcome"] = "budget"
    workspace.write_log(log)
    agent_runs.forget()
    agent_runs.script = [writes("more.py"), verdict(), lambda tools: "Clean."]

    assert cli.main(["apply", str(plan)]) == 0

    assert read_log(plan)["runs"][-1]["trigger"] == "resume"


QUEUE_PLAN = """\
# Generated plan

## Steps
1. Create `feature.py`.

## Category
feat, S
"""


def queue(plan: StoredPlan, agent_runs: FakeAgentRuns, github: FakeGitHub) -> str:
    """Publish a small plan, mark it ready, and have it join the merge queue."""
    configure('[github]\nauto_merge = "M"\n')
    github.queue_branches = {"main"}
    plan.write_text(QUEUE_PLAN, encoding="utf-8")
    publish_first(plan, agent_runs)
    github.checks_ran_on(read_log(plan)["head_commit"])
    assert cli.main(["apply", str(plan)]) == 0
    assert cli.main(["apply", str(plan)]) == 0
    head = read_log(plan)["head_commit"]
    assert github.queued == [(7, head)]
    return head


def removed(reason: str, *, by_person: bool = False) -> MergeQueueState:
    return MergeQueueState(False, False, QueueRemoval(reason, by_person))


def test_a_queued_pull_request_starts_no_run_and_is_not_queued_again(
    plan: StoredPlan,
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    queue(plan, agent_runs, github)
    github.comments = [
        Comment(1, "conversation", "maintainer", "OWNER", "Rename it.", "t1")
    ]
    monkeypatch.setattr(
        apply_command,
        "_prepare_repository",
        lambda *args: pytest.fail("a queued pull request must not open a clone"),
    )
    capsys.readouterr()

    assert cli.main(["apply", str(plan)]) == 0

    assert printed(capsys.readouterr().out) == [
        f"The pull request waits in the merge queue: {PULL_REQUEST_URL}"
    ]
    assert len(github.queued) == 1
    assert agent_runs.requests == []
    assert len(read_log(plan)["runs"]) == 1


def test_a_queued_merge_is_recorded_once_github_reports_it_merged(
    plan: StoredPlan,
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
    capsys: pytest.CaptureFixture[str],
) -> None:
    queue(plan, agent_runs, github)
    assert read_log(plan)["status"] == "pr_open"
    github.pull_request_states[7] = "merged"
    github.pull_request_file_list = (PullRequestFile("feature.py", "added", 1, 0),)
    capsys.readouterr()

    assert cli.main(["apply", str(plan)]) == 0

    assert f"Pull request merged: {PULL_REQUEST_URL}. Nothing more to do." in printed(
        capsys.readouterr().out
    )
    log = read_log(plan)
    assert log["status"] == "merged"
    assert log["merged"]["changed"] == ["feature.py"]
    assert log["issue_closed"] is True
    assert github.closed_issue_numbers == [42]
    assert github.queue_state_lookups == []


@pytest.mark.parametrize(
    ("reason", "said"),
    [
        ("failed_checks", "its checks failed merged into the base branch"),
        ("merge_conflict", "it conflicts with the base branch"),
    ],
)
def test_a_removal_a_run_can_fix_is_told_to_the_run_and_the_new_commit_queued(
    plan: StoredPlan,
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
    suite_results: list[CompletedProcess[str]],
    capsys: pytest.CaptureFixture[str],
    reason: str,
    said: str,
) -> None:
    head = queue(plan, agent_runs, github)
    github.queue_state = removed(reason)
    suite_results.append(failed("FAILED test_feature.py::test_value"))
    agent_runs.script = [writes("feature.py", "VALUE = 2\n"), verdict()]
    capsys.readouterr()

    assert cli.main(["apply", str(plan)]) == 0

    assert f"The merge queue removed the pull request: {said} ({reason})." in printed(
        capsys.readouterr().out
    )
    log = read_log(plan)
    run = log["runs"][-1]
    assert (run["trigger"], run["outcome"]) == ("merge_queue", "published")
    assert run["merge_queue_removal"] == reason
    assert [entry["input"] for entry in run["rounds"]] == [
        "merge_queue_check",
        "merge_queue",
    ]
    assert (
        f"The merge queue removed the pull request: {said}" in (agent_runs.requests[0])
    )
    assert log["merge_queue"] == {
        "queued": False,
        "heads": [head],
        "removals": [{"head": head, "reason": reason}],
    }
    new_head = log["head_commit"]
    assert new_head != head
    github.checks_ran_on(new_head)
    for _ in range(2):  # mark ready again, then queue
        assert cli.main(["apply", str(plan)]) == 0

    assert github.queued == [(7, head), (7, new_head)]
    assert read_log(plan)["merge_queue"]["queued"] is True


def test_a_fix_run_that_finds_nothing_to_fix_queues_the_same_head_again(
    plan: StoredPlan,
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
    capsys: pytest.CaptureFixture[str],
) -> None:
    head = queue(plan, agent_runs, github)
    github.queue_state = removed("failed_checks")
    capsys.readouterr()

    assert cli.main(["apply", str(plan)]) == 0

    assert "Started implementing the changes" not in capsys.readouterr().out

    run = read_log(plan)["runs"][-1]
    assert (run["trigger"], run["outcome"]) == ("merge_queue", "published")
    assert [entry["input"] for entry in run["rounds"]] == ["merge_queue_check"]
    assert agent_runs.requests == []
    assert read_log(plan)["head_commit"] == head

    for _ in range(2):  # mark ready again, then queue
        assert cli.main(["apply", str(plan)]) == 0

    assert github.queued == [(7, head), (7, head)]


def test_another_removal_queues_the_same_head_again_at_most_twice(
    plan: StoredPlan,
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
    capsys: pytest.CaptureFixture[str],
) -> None:
    head = queue(plan, agent_runs, github)
    github.queue_state = removed("timed_out")
    capsys.readouterr()

    assert cli.main(["apply", str(plan)]) == 0

    out = printed(capsys.readouterr().out)
    assert (
        "The merge queue removed the pull request: GitHub gives the reason "
        "'timed_out'." in out
    )
    assert f"Added the pull request to the merge queue: {PULL_REQUEST_URL}" in out
    assert github.queued == [(7, head), (7, head)]
    assert len(read_log(plan)["runs"]) == 1

    assert cli.main(["apply", str(plan)]) == 0

    assert github.queued == [(7, head), (7, head)]
    assert (
        f"Its head commit {head[:7]} was queued 2 times, so it is left to a person."
        in printed(capsys.readouterr().out)
    )
    log = read_log(plan)
    assert log["merge_queue"]["queued"] is False
    assert len(log["merge_queue"]["removals"]) == 2


@pytest.mark.parametrize(
    "state",
    [
        removed("manual", by_person=True),
        MergeQueueState(False, True, QueueRemoval("dequeued", False)),
    ],
)
def test_a_pull_request_a_person_took_out_of_the_queue_is_left_to_them(
    plan: StoredPlan,
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
    capsys: pytest.CaptureFixture[str],
    state: MergeQueueState,
) -> None:
    queue(plan, agent_runs, github)
    github.queue_state = state
    capsys.readouterr()

    assert cli.main(["apply", str(plan)]) == 0
    assert cli.main(["apply", str(plan)]) == 0

    assert "A person took it out of the queue, so it is left to them." in printed(
        capsys.readouterr().out
    )
    assert len(github.queued) == 1
    assert len(read_log(plan)["runs"]) == 1
    assert read_log(plan)["merge_queue"]["manual"] is True


def test_an_unreadable_queue_ends_the_call_without_a_run(
    plan: StoredPlan,
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
    capsys: pytest.CaptureFixture[str],
) -> None:
    queue(plan, agent_runs, github)
    github.queue_state_error = GitError("gh failed: HTTP 502")
    capsys.readouterr()

    assert cli.main(["apply", str(plan)]) == 0

    assert "Could not read the merge queue: gh failed: HTTP 502" in (
        capsys.readouterr().err
    )
    assert len(github.queued) == 1
    assert read_log(plan)["merge_queue"]["queued"] is True
