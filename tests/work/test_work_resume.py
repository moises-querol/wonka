from __future__ import annotations

from pathlib import Path
from subprocess import CompletedProcess
from typing import cast

import pytest
from fake_github import FakeGitHub, notices
from helpers import (
    ALREADY_DONE_PLAN,
    PERSON_ONLY_PLAN,
    PLAN,
    PULL_REQUEST_URL,
    SMALLER_PLAN,
    SPLIT_PLAN,
    FakeAgentRuns,
    StoredPlan,
    configure,
    failed,
    fenced,
    git,
    read_log,
    spent,
    spent_error,
    verdict,
    writes,
)

from wonka import cli, settings
from wonka.git import (
    Check,
    Comment,
    GitError,
    IssueReference,
    LabelledIssue,
)
from wonka.store import open_store
from wonka.work import command as work_command
from wonka.work import credit as work_credit
from wonka.workspace.log import Log


def _fails_twice(
    agent_runs: FakeAgentRuns, suite_results: list[CompletedProcess[str]]
) -> None:
    """Plan once, then two runs whose tests still fail after their one round."""
    configure("[apply]\nmax_rounds = 1\n")
    suite_results += [failed("FAILED test_feature - still broken")] * 2
    agent_runs.script = [
        lambda tools: PLAN,
        writes("feature.py"),
        writes("feature.py", "VALUE = 2\n"),
    ]


def test_an_unfinished_run_is_resumed_then_published_as_a_draft(
    labelled: StoredPlan,
    agent_runs: FakeAgentRuns,
    suite_results: list[CompletedProcess[str]],
    github: FakeGitHub,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _fails_twice(agent_runs, suite_results)

    assert cli.main(["work", "acme/widgets"]) == 1

    assert github.created == []
    assert "### Wonka: The last run did not finish" in github.status()
    assert github.added_labels == [(42, "wk-planned")]
    assert "waiting" not in read_log(labelled)

    assert cli.main(["work", "acme/widgets"]) == 1

    # The same plan was resumed, not planned again.
    assert len(agent_runs.requests) == 3
    (created,) = github.created
    assert created["draft"] is True
    assert "**Unfinished.**" in created["body"]
    assert "still broken" in created["body"]
    log = read_log(labelled)
    assert [run["trigger"] for run in log["runs"]] == ["plan", "resume"]
    assert log["runs"][-1]["outcome"] == "stalled"
    status = github.status()
    assert "### Wonka: Stopped: the work did not finish" in status
    assert "still broken" in status
    assert (42, "wk-stuck") in github.added_labels
    assert log["waiting"]["situation"] == "attention"
    assert log["waiting"]["phase"] == "Stopped: the work did not finish"
    # The conversation moved to the draft: the notice is there, with what failed.
    (notice,) = [
        (number, body)
        for number, body in github.posted.values()
        if "could not finish" in body
    ]
    assert notice[0] == 7
    assert "Comment here with what to change" in notice[1]
    assert "still broken" in notice[1]
    assert f"Judged at commit {log['head_commit']}." in notice[1]
    assert f"Judged at commit {log['head_commit']}." in created["body"]
    agent_runs.forget()
    capsys.readouterr()

    assert cli.main(["work", "acme/widgets"]) == 0

    assert agent_runs.requests == []
    assert (
        "The work stopped unfinished; it goes on once a person comments on "
        "https://github.com/acme/widgets/pull/7 or pushes to its branch."
    ) in capsys.readouterr().out


def _interrupt(tools: object) -> str:
    raise KeyboardInterrupt


def _outage(tools: object) -> str:
    raise GitError("gh failed: gh: Bad Gateway (HTTP 502)")


def test_a_run_a_third_party_stopped_is_not_counted_as_unfinished(
    labelled: StoredPlan, agent_runs: FakeAgentRuns, github: FakeGitHub
) -> None:
    agent_runs.script = [
        lambda tools: PLAN,
        _outage,
        _outage,
        _outage,
        writes("feature.py"),
        verdict(),
    ]

    for _ in range(3):
        assert cli.main(["work", "acme/widgets"]) == 1
    log = read_log(labelled)
    assert [run["outcome"] for run in log["runs"]] == ["unavailable"] * 3
    assert log["status"] == "failed"
    assert "HTTP 502" in github.status()

    assert cli.main(["work", "acme/widgets"]) == 0

    assert read_log(labelled)["runs"][-1]["outcome"] == "published"
    assert github.created


def test_a_spent_balance_pauses_the_work_until_it_is_topped_up(
    labelled: StoredPlan,
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    agent_runs.script = [lambda tools: PLAN, spent, writes("feature.py"), verdict()]
    with pytest.raises(SystemExit):
        cli.main(["work", "acme/widgets"])
    capsys.readouterr()
    agent_runs.model.probe_outcome = spent_error()
    listed = len(github.listed)

    for _ in range(3):
        assert cli.main(["work", "acme/widgets"]) == 0
    # The passes after the first say nothing new.
    assert capsys.readouterr().out.count("Paused: the provider account of") == 1

    log = read_log(labelled)
    assert [run["outcome"] for run in log["runs"]] == ["out_of_credit"]
    assert len(github.listed) == listed
    assert agent_runs.model.probe_requests == [work_credit._CHECK_REQUEST] * 3
    assert "Paused: the model provider is out of credit" in github.status()
    assert "wk-stuck" not in log["status_labels"]
    # The status comment was first posted paused, which notified by itself.
    assert notices(github) == []

    agent_runs.model.probe_outcome = "tool_call"
    assert cli.main(["work", "acme/widgets"]) == 0

    assert [run["outcome"] for run in read_log(labelled)["runs"]] == [
        "out_of_credit",
        "published",
    ]
    assert github.created
    assert "Paused" not in github.status()
    assert open_store(tmp_path / "workspace").outages() == []


def test_a_new_refusal_after_an_outage_starts_another(
    labelled: StoredPlan, agent_runs: FakeAgentRuns, tmp_path: Path
) -> None:
    agent_runs.script = [lambda tools: PLAN, spent, spent]
    with pytest.raises(SystemExit):
        cli.main(["work", "acme/widgets"])

    # The check finds credit, then the run is refused again.
    with pytest.raises(SystemExit):
        cli.main(["work", "acme/widgets"])
    agent_runs.model.probe_outcome = spent_error()
    assert cli.main(["work", "acme/widgets"]) == 0

    runs = read_log(labelled)["runs"]
    assert [run["outcome"] for run in runs] == ["out_of_credit"] * 2
    assert open_store(tmp_path / "workspace").outages() != []


def test_a_refusal_records_the_model_it_refused(
    labelled: StoredPlan, agent_runs: FakeAgentRuns, tmp_path: Path
) -> None:
    agent_runs.script = [lambda tools: PLAN, spent]

    with pytest.raises(SystemExit):
        cli.main(["work", "acme/widgets"])

    (outage,) = open_store(tmp_path / "workspace").outages()
    assert outage.model == settings.model_settings()["implement"].label
    assert outage.reason == "out_of_credit"
    assert outage.detail


def test_an_outage_does_not_hold_back_a_provider_switched_in_the_config(
    labelled: StoredPlan,
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    agent_runs.script = [lambda tools: PLAN, spent, writes("feature.py"), verdict()]
    with pytest.raises(SystemExit):
        cli.main(["work", "acme/widgets"])
    agent_runs.model.probe_outcome = spent_error()

    monkeypatch.setenv("WONKA_MODEL", "deepseek-v4-pro")
    monkeypatch.setenv("DEEPSEEK_API_KEY", "test-key")
    assert cli.main(["work", "acme/widgets"]) == 0

    assert agent_runs.model.probe_requests == []
    assert read_log(labelled)["runs"][-1]["outcome"] == "published"
    assert github.created


def test_a_spent_balance_stops_the_pass_before_the_next_issue(
    labelled: StoredPlan,
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
    capsys: pytest.CaptureFixture[str],
) -> None:
    later = IssueReference("acme", "widgets", 43)
    github.labelled = [*github.labelled, LabelledIssue(later)]
    agent_runs.script = [lambda tools: PLAN, spent]

    with pytest.raises(SystemExit):
        cli.main(["work", "acme/widgets"])

    assert read_log(labelled)["runs"][-1]["outcome"] == "out_of_credit"
    assert "issues/43" not in capsys.readouterr().out


def test_a_refused_run_a_person_started_is_tried_again_without_them() -> None:
    runs = [{"outcome": "stalled"}, {"outcome": "out_of_credit"}]
    log = {"runs": runs, "plan_sha256": work_command.plan_hash(PLAN)}

    assert not work_command._gave_up(cast(Log, log), PLAN)
    assert work_command._gave_up(cast(Log, {**log, "runs": runs[:1]}), PLAN)


def test_a_lasting_failure_still_counts_as_unfinished(
    labelled: StoredPlan, agent_runs: FakeAgentRuns
) -> None:
    def refused(tools: object) -> str:
        raise GitError("gh failed: gh: Bad credentials (HTTP 401)")

    agent_runs.script = [lambda tools: PLAN, refused, refused, _outage]

    for _ in range(3):
        cli.main(["work", "acme/widgets"])

    assert [run["outcome"] for run in read_log(labelled)["runs"]] == ["error"] * 2


def test_too_many_runs_a_third_party_stopped_wait_for_a_person(
    labelled: StoredPlan, agent_runs: FakeAgentRuns, github: FakeGitHub
) -> None:
    agent_runs.script = [lambda tools: PLAN, *[_outage] * 9]

    for _ in range(7):
        cli.main(["work", "acme/widgets"])

    assert [run["outcome"] for run in read_log(labelled)["runs"]] == ["unavailable"] * 5
    assert "HTTP 502" in github.status()


def test_an_interrupted_run_is_not_counted_as_unfinished(
    labelled: StoredPlan,
    agent_runs: FakeAgentRuns,
    suite_results: list[CompletedProcess[str]],
    github: FakeGitHub,
) -> None:
    configure("[apply]\nmax_rounds = 1\n")
    suite_results.append(failed("FAILED test_feature - still broken"))
    agent_runs.script = [lambda tools: PLAN, _interrupt, writes("feature.py")]

    with pytest.raises(SystemExit) as stopped:
        cli.main(["work", "acme/widgets"])
    assert stopped.value.code == 130
    assert read_log(labelled)["runs"][0]["outcome"] == "interrupted"

    assert cli.main(["work", "acme/widgets"]) == 1

    log = read_log(labelled)
    assert [run["trigger"] for run in log["runs"]] == ["plan", "plan"]
    assert github.created == []
    status = github.status()
    assert "### Wonka: The last run did not finish" in status
    assert "KeyboardInterrupt" not in status
    assert not [
        body for _, body in github.posted.values() if "could not finish" in body
    ]


def _person(identifier: int, body: str, *, bot: bool = False) -> Comment:
    author = "rabbit[bot]" if bot else "maintainer"
    return Comment(identifier, "conversation", author, "OWNER", body, "t", bot=bot)


def test_a_person_s_comment_on_the_draft_resumes_the_stopped_work(
    labelled: StoredPlan,
    agent_runs: FakeAgentRuns,
    suite_results: list[CompletedProcess[str]],
    github: FakeGitHub,
) -> None:
    _fails_twice(agent_runs, suite_results)
    cli.main(["work", "acme/widgets"])
    cli.main(["work", "acme/widgets"])
    agent_runs.forget()
    github.on_pull_request = [_person(201, "Looks good, carry on.", bot=True)]
    github.check_runs = [Check(1, "lint", "completed", "failure", "")]
    github.checks_ran_on(read_log(labelled)["head_commit"])

    assert cli.main(["work", "acme/widgets"]) == 0

    # Neither a bot nor a failed check resumes it.
    assert agent_runs.requests == []
    github.on_pull_request.append(_person(202, "Rename it to `answer`."))
    agent_runs.script = [
        writes("feature.py", "answer = 1\n"),
        verdict(),
        lambda tools: "Clean.",
    ]

    assert cli.main(["work", "acme/widgets"]) == 0

    log = read_log(labelled)
    assert log["runs"][-1]["trigger"] == "pr_comments"
    assert log["runs"][-1]["outcome"] == "published"
    assert "Rename it to `answer`." in agent_runs.requests[0]
    # The notice in the description says the work is now done, at which commit.
    body = github.bodies[7]
    assert f"criterion is now met at commit {log['head_commit']}" in body
    assert "**Unfinished.**" not in body


def test_planning_again_starts_a_new_pull_request_and_closes_the_old_one(
    labelled: StoredPlan,
    agent_runs: FakeAgentRuns,
    suite_results: list[CompletedProcess[str]],
    github: FakeGitHub,
    origin: Path,
) -> None:
    _fails_twice(agent_runs, suite_results)
    cli.main(["work", "acme/widgets"])
    cli.main(["work", "acme/widgets"])
    old_branch = read_log(labelled)["branch"]
    github.on_issue = [_person(101, "/wonka plan Smaller.")]
    agent_runs.forget()
    agent_runs.script = [
        lambda tools: SMALLER_PLAN,
        writes("small.py"),
        verdict(),
        lambda tools: "Clean.",
    ]

    assert cli.main(["work", "acme/widgets"]) == 0

    planning = agent_runs.requests[0]
    assert fenced(planning, "plan") == PLAN
    assert "still broken" in fenced(planning, "failure")
    log = read_log(labelled)
    assert log["branch"] == f"{old_branch}-2"
    assert log["pull_request"]["number"] == 8
    assert github.created[-1]["branch"] == f"{old_branch}-2"
    assert github.closed == [7]
    assert any(
        number == 7 and "Superseded by https://github.com/acme/widgets/pull/8" in body
        for number, body in github.posted.values()
    )
    assert "superseded_work" not in log
    # The new branch starts from the base branch, without the old work.
    files = git(origin, "ls-tree", "--name-only", f"{old_branch}-2").splitlines()
    assert "small.py" in files
    assert "feature.py" not in files


def _publishes(agent_runs: FakeAgentRuns) -> None:
    """Plan once, and implement the plan in one clean round."""
    agent_runs.script = [
        lambda tools: PLAN,
        writes("feature.py"),
        verdict(),
        lambda tools: "Clean.",
    ]


def _plans_again(
    github: FakeGitHub, agent_runs: FakeAgentRuns, identifier: int, plan: str
) -> None:
    """Have a person comment `/wonka plan` on the issue, which plans `plan`."""
    github.on_issue.append(_person(identifier, "/wonka plan Drop what is live."))
    agent_runs.forget()
    agent_runs.script = [lambda tools: plan]


@pytest.mark.parametrize("plan", ["person_only", "already_done"])
def test_a_new_plan_with_nothing_to_code_goes_on_with_the_open_pull_request(
    labelled: StoredPlan, agent_runs: FakeAgentRuns, github: FakeGitHub, plan: str
) -> None:
    _publishes(agent_runs)
    cli.main(["work", "acme/widgets"])
    new_plan = PERSON_ONLY_PLAN if plan == "person_only" else ALREADY_DONE_PLAN
    _plans_again(github, agent_runs, 101, new_plan)

    assert cli.main(["work", "acme/widgets"]) == 0

    log = read_log(labelled)
    assert log["pull_request"]["number"] == 7
    assert log["status"] == "pr_open"
    assert "superseded_work" not in log
    assert [run["outcome"] for run in log["runs"]] == ["published"]
    assert github.closed == []
    assert github.closed_issue_numbers == []
    assert len(github.created) == 1

    github.on_pull_request = [_person(201, "Rename it to `answer`.")]
    agent_runs.script = [
        writes("feature.py", "answer = 1\n"),
        verdict(),
        lambda tools: "Clean.",
    ]

    assert cli.main(["work", "acme/widgets"]) == 0

    log = read_log(labelled)
    assert log["runs"][-1]["trigger"] == "pr_comments"
    assert log["runs"][-1]["outcome"] == "published"
    assert github.closed_issue_numbers == []
    assert len(github.created) == 1


def test_a_refused_new_plan_keeps_the_open_pull_request(
    labelled: StoredPlan, agent_runs: FakeAgentRuns, github: FakeGitHub
) -> None:
    _publishes(agent_runs)
    cli.main(["work", "acme/widgets"])
    _plans_again(github, agent_runs, 101, "## Refused\nOut of scope.\n")

    assert cli.main(["work", "acme/widgets"]) == 0

    log = read_log(labelled)
    assert log["pull_request"]["number"] == 7
    assert log["status"] == "pr_open"
    assert github.closed == []
    assert f"**Pull request:** {PULL_REQUEST_URL}" in github.status()
    github.on_pull_request = [_person(201, "/wonka help")]

    assert cli.main(["work", "acme/widgets"]) == 0

    log = read_log(labelled)
    assert [entry["id"] for entry in log["commands"]] == [101, 201]
    assert len(log["runs"]) == 1
    assert any(
        number == 7 and "| `/wonka help` |" in body
        for number, body in github.posted.values()
    )
    assert github.closed == []


def _replaced_by_unfinished_work(
    agent_runs: FakeAgentRuns,
    suite_results: list[CompletedProcess[str]],
    github: FakeGitHub,
) -> None:
    """Publish a pull request, then plan it afresh with work that fails once,
    so the new plan has no pull request of its own yet."""
    _publishes(agent_runs)
    cli.main(["work", "acme/widgets"])
    configure("[apply]\nmax_rounds = 1\n")
    suite_results.append(failed("FAILED test_feature - still broken"))
    _plans_again(github, agent_runs, 101, SMALLER_PLAN)
    agent_runs.script.append(writes("small.py"))
    cli.main(["work", "acme/widgets"])


def test_a_new_plan_with_nothing_to_code_takes_back_the_superseded_pull_request(
    labelled: StoredPlan,
    agent_runs: FakeAgentRuns,
    suite_results: list[CompletedProcess[str]],
    github: FakeGitHub,
) -> None:
    _replaced_by_unfinished_work(agent_runs, suite_results, github)
    branch = read_log(labelled)["superseded_work"]["branch"]
    _plans_again(github, agent_runs, 102, ALREADY_DONE_PLAN)

    assert cli.main(["work", "acme/widgets"]) == 0

    log = read_log(labelled)
    assert log["pull_request"]["number"] == 7
    assert log["branch"] == branch
    assert log["status"] == "pr_open"
    assert "superseded_work" not in log
    assert github.closed == []
    assert github.closed_issue_numbers == []


def test_planning_again_replaces_a_split_plan_none_of_whose_pieces_is_filed(
    labelled: StoredPlan,
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def refuse(slug: str, title: str, body: str) -> IssueReference:
        raise GitError("gh failed: HTTP 502")

    agent_runs.script = [lambda tools: SPLIT_PLAN]
    with monkeypatch.context() as patched:
        patched.setattr(github, "create_issue", refuse)
        assert cli.main(["work", "acme/widgets"]) == 1
    github.on_issue = [_person(101, "/wonka plan Keep it to one pull request.")]
    agent_runs.forget()
    agent_runs.script = [
        lambda tools: SMALLER_PLAN,
        writes("feature.py"),
        verdict(),
        lambda tools: "Clean.",
    ]

    assert cli.main(["work", "acme/widgets"]) == 0

    assert len(github.created) == 1
    assert github.created_issues == []
    assert "## Split" not in labelled.read_text(encoding="utf-8")
