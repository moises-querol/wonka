from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from subprocess import CompletedProcess
from typing import Any

import pytest
from helpers import (
    BRANCH,
    PULL_REQUEST_URL,
    FakeAgentRuns,
    FakeGitHub,
    config_file,
    configure,
    failed,
    git,
    printed,
    publish_first,
    read_log,
    subjects,
    verdict,
    writes,
)

from wonka import cli
from wonka.apply.command import apply_held, plan_hash
from wonka.apply.draft import merge_lock
from wonka.bot import IDENTITY
from wonka.git import (
    Check,
    Comment,
    GitError,
    GitHub,
    PullRequest,
    PullRequestFile,
    UserAccount,
)
from wonka.git import github as github_module
from wonka.plan.sections import AMENDED
from wonka.profiles import merged_profile

PASSED = Check(1, "tests", "completed", "success", actions=True)
SKIPPED = Check(2, "docs", "completed", "skipped")
FAILED = Check(3, "lint", "completed", "failure", actions=True)
RUNNING = Check(4, "build", "in_progress", None)
PASSED_STATUS = Check(
    5,
    "ci/external",
    "completed",
    "success",
    html_url="https://ci.example.com/statuses/5",
)
FAILED_STATUS = Check(
    6,
    "ci/external",
    "completed",
    "failure",
    summary="Build failed",
    html_url="https://ci.example.com/statuses/6",
)


@pytest.fixture
def published(plan: Path, agent_runs: FakeAgentRuns, github: FakeGitHub) -> Path:
    """A plan whose draft pull request is open, with checks on Wonka's commit."""
    publish_first(plan, agent_runs)
    github.checks_ran_on(read_log(plan)["head_commit"])
    agent_runs.forget()
    return plan


def test_a_draft_is_marked_ready_once_every_check_passed(
    published: Path, github: FakeGitHub, capsys: pytest.CaptureFixture[str]
) -> None:
    assert github.created[0]["draft"] is True
    assert read_log(published)["draft_state"] == "draft"
    github.check_runs = [PASSED, SKIPPED]
    capsys.readouterr()

    assert cli.main(["apply", str(published)]) == 0

    assert github.drafts == [False]
    assert read_log(published)["draft_state"] == "ready"
    assert (
        "Every check passed; marked the pull request ready for review."
        in capsys.readouterr().out
    )

    assert cli.main(["apply", str(published)]) == 0
    assert github.drafts == [False]


def fix_ci(plan: Path, agent_runs: FakeAgentRuns, github: FakeGitHub) -> None:
    """Have a run fix a failed check, leaving the draft two commits long."""
    github.check_runs = [FAILED]
    github.logs = {3: "feature.py:1:1: E501 line too long"}
    agent_runs.script = [writes("feature.py", "VALUE = 2\n"), verdict()]
    assert cli.main(["apply", str(plan)]) == 0
    github.checks_ran_on(read_log(plan)["head_commit"])
    github.check_runs = [PASSED]
    agent_runs.forget()


def test_marking_ready_squashes_the_commits_once(
    published: Path, agent_runs: FakeAgentRuns, github: FakeGitHub, origin: Path
) -> None:
    fix_ci(published, agent_runs, github)
    assert subjects(origin) == [
        "fix: make CI pass (#42)",
        "feat: add the feature (#42)",
    ]

    assert cli.main(["apply", str(published)]) == 0

    assert github.drafts == [False]
    assert subjects(origin) == ["feat: add the feature (#42)"]
    assert git(origin, "show", f"{BRANCH}:feature.py") == "VALUE = 2"
    log = read_log(published)
    assert log["head_commit"] == git(origin, "rev-parse", BRANCH)
    assert log["squashed"] is True

    github.checks_ran_on(log["head_commit"])
    github.comments = [
        Comment(1, "conversation", "maintainer", "OWNER", "Rename it.", "t1")
    ]
    agent_runs.script = [writes("feature.py", "RENAMED = 1\n"), verdict()]
    assert cli.main(["apply", str(published)]) == 0
    github.checks_ran_on(read_log(published)["head_commit"])
    github.comments = []
    assert cli.main(["apply", str(published)]) == 0

    assert github.drafts == [False, True, False]
    assert len(subjects(origin)) == 2


def test_a_draft_github_updated_is_marked_ready_once_its_head_passed(
    published: Path,
    github: FakeGitHub,
    origin: Path,
    tmp_path: Path,
    push_to_origin: Callable[..., None],
) -> None:
    push_to_origin("upstream.py", "UPSTREAM = 1\n")
    other = tmp_path / "other"
    git(other, "switch", BRANCH)
    git(other, "merge", "--no-edit", "origin/main")
    git(other, "push", "origin", BRANCH)
    github.checks_ran_on(git(origin, "rev-parse", BRANCH))
    github.check_runs = [PASSED]

    assert cli.main(["apply", str(published)]) == 0

    assert github.drafts == [False]


def test_a_clone_whose_files_differ_from_the_passed_head_is_not_squashed(
    published: Path, agent_runs: FakeAgentRuns, github: FakeGitHub, origin: Path
) -> None:
    first = read_log(published)["head_commit"]
    fix_ci(published, agent_runs, github)
    github.checks_ran_on(first)

    assert cli.main(["apply", str(published)]) == 0

    assert github.drafts == [False]
    assert len(subjects(origin)) == 2
    assert read_log(published)["squashed"] is True


def test_squash_false_keeps_every_commit(
    published: Path, agent_runs: FakeAgentRuns, github: FakeGitHub, origin: Path
) -> None:
    configure("[github]\nsquash = false\n")
    fix_ci(published, agent_runs, github)

    assert cli.main(["apply", str(published)]) == 0

    assert github.drafts == [False]
    assert len(subjects(origin)) == 2


@pytest.mark.parametrize("checks", [[PASSED, RUNNING], [PASSED, FAILED]])
def test_a_draft_stays_one_while_a_check_runs_or_failed(
    published: Path, github: FakeGitHub, checks: list[Check]
) -> None:
    github.check_runs = checks

    cli.main(["apply", str(published)])

    assert False not in github.drafts
    assert read_log(published)["draft_state"] == "draft"


def test_a_draft_whose_only_check_is_a_passing_status_is_marked_ready(
    published: Path, github: FakeGitHub
) -> None:
    github.check_statuses = [PASSED_STATUS]

    assert cli.main(["apply", str(published)]) == 0

    assert github.drafts == [False]
    assert read_log(published)["draft_state"] == "ready"


def test_a_failed_status_on_the_head_keeps_the_draft_and_blocks_the_merge(
    published: Path, agent_runs: FakeAgentRuns, github: FakeGitHub
) -> None:
    configure('[github]\nauto_merge = "M"\n')
    github.check_statuses = [FAILED_STATUS]
    github.pull_request_file_list = (PullRequestFile("feature.py", "added", 1, 0),)
    agent_runs.script = [
        lambda tools: "The status comes from another service.",
        verdict(),
    ]

    assert cli.main(["apply", str(published)]) == 0

    assert github.drafts == []
    assert github.merges == []

    assert cli.main(["apply", str(published)]) == 0

    assert github.drafts == []
    assert github.merges == []
    assert read_log(published)["draft_state"] == "draft"
    assert read_log(published)["status"] == "pr_open"


def test_no_checks_in_a_repository_with_workflows_waits_for_ci(
    plan: Path,
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
    push_to_origin: Callable[..., None],
    capsys: pytest.CaptureFixture[str],
) -> None:
    configure('[github]\nauto_merge = "M"\n')
    push_to_origin(".github/workflows/ci.yml", "on: push\n")
    publish(plan, agent_runs, github)
    capsys.readouterr()

    assert cli.main(["apply", str(plan)]) == 0

    assert github.drafts == []
    assert github.merges == []
    assert (
        "Not marking the pull request ready or merging: its CI has not started yet; "
        "if its workflows do not run on pull requests, a person has to act."
        in printed(capsys.readouterr().out)
    )


def test_no_checks_without_ci_merges_only_on_clean_evidence(
    plan: Path, agent_runs: FakeAgentRuns, github: FakeGitHub
) -> None:
    configure('[github]\nauto_merge = "M"\n')
    publish(plan, agent_runs, github)

    mark_ready(plan)
    assert github.drafts == [False]

    assert cli.main(["apply", str(plan)]) == 0

    assert github.merges == [(7, TITLE, read_log(plan)["head_commit"])]
    assert read_log(plan)["status"] == "merged"


def test_a_head_pushed_after_the_clone_was_updated_is_not_merged(
    plan: Path,
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
    capsys: pytest.CaptureFixture[str],
) -> None:
    configure('[github]\nauto_merge = "M"\n')
    publish(plan, agent_runs, github)
    mark_ready(plan)
    # Someone pushed after the fetch, and checks already passed on their head.
    github.checks_ran_on("f" * 40)
    capsys.readouterr()

    assert cli.main(["apply", str(plan)]) == 0

    assert github.merges == []
    log = read_log(plan)
    assert log["status"] == "pr_open"
    assert "merge_refused" not in log
    assert (
        "Not marking the pull request ready or merging: the commit it recorded "
        "is not the pull request's latest." in printed(capsys.readouterr().out)
    )


def test_no_checks_prints_the_blocking_condition_and_keeps_merge_refused_unset(
    plan: Path,
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
    capsys: pytest.CaptureFixture[str],
) -> None:
    configure('[github]\nauto_merge = "M"\n')
    plan.write_text(PLAN, encoding="utf-8")
    unmet = verdict(False, "Docs are updated", "README has no section")
    agent_runs.script = [writes("feature.py"), unmet, lambda tools: "Stuck.", unmet]
    assert cli.main(["apply", str(plan)]) == 1
    github.checks_ran_on(read_log(plan)["head_commit"])
    capsys.readouterr()

    assert cli.main(["apply", str(plan)]) == 0

    assert github.merges == []
    assert "merge_refused" not in read_log(plan)
    assert (
        "Not marking the pull request ready or merging: its last run did not publish."
        in printed(capsys.readouterr().out)
    )

    github.comments = [
        Comment(1, "conversation", "maintainer", "OWNER", "Rename it.", "t1")
    ]
    agent_runs.script = [writes("feature.py", "RENAMED = 1\n"), verdict()]
    assert cli.main(["apply", str(plan)]) == 0
    github.checks_ran_on(read_log(plan)["head_commit"])
    mark_ready(plan)
    github.checks_ran_on(read_log(plan)["head_commit"])

    assert cli.main(["apply", str(plan)]) == 0

    assert read_log(plan)["status"] == "merged"


def _last_round(log: dict[str, Any]) -> dict[str, Any]:
    return log["runs"][-1]["rounds"][-1]


@pytest.mark.parametrize(
    ("spoil", "condition"),
    [
        (lambda log: log["runs"][-1].update(error="x"), "ended with an error"),
        (lambda log: log["runs"][-1].update(failure="x"), "stopped unfinished"),
        (lambda log: _last_round(log)["tests"].update(exit_code=1), "tests did not"),
        (lambda log: _last_round(log).update(tests=None), "tests did not"),
        (lambda log: _last_round(log)["review"].update(passed=False), "review did not"),
        (lambda log: _last_round(log).update(review=None), "review did not"),
    ],
)
def test_no_checks_stays_a_draft_when_the_log_lacks_evidence(
    plan: Path,
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
    capsys: pytest.CaptureFixture[str],
    spoil: Callable[[dict[str, Any]], None],
    condition: str,
) -> None:
    configure('[github]\nauto_merge = "M"\n')
    publish(plan, agent_runs, github)
    log = read_log(plan)
    spoil(log)
    (plan.parent / "log.json").write_text(json.dumps(log), encoding="utf-8")
    capsys.readouterr()

    assert cli.main(["apply", str(plan)]) == 0

    assert github.drafts == []
    assert github.merges == []
    assert condition in capsys.readouterr().out
    assert "merge_refused" not in read_log(plan)


@pytest.mark.parametrize(
    "reverted",
    [
        lambda suite_results: suite_results.extend(
            [CompletedProcess([], 0, "", ""), failed("broken")]
        ),
        lambda suite_results: None,
    ],
    ids=["tests", "review"],
)
def test_no_checks_ignores_a_reverted_refactor(
    plan: Path,
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
    suite_results: list[CompletedProcess[str]],
    capsys: pytest.CaptureFixture[str],
    reverted: Callable[[list[CompletedProcess[str]]], None],
) -> None:
    reverted(suite_results)
    agent_runs.script = [
        writes("feature.py"),
        verdict(),
        writes("feature.py", "VALUE = 2\n"),
        verdict(False, "The value is 1", "feature.py sets 2"),
    ]
    assert cli.main(["apply", str(plan)]) == 0
    assert read_log(plan)["runs"][-1]["refactor"]["outcome"] == "reverted"
    github.checks_ran_on(read_log(plan)["head_commit"])
    capsys.readouterr()

    assert cli.main(["apply", str(plan)]) == 0

    assert github.drafts == [False]
    assert (
        "Its last run was clean; marked the pull request ready for review."
        in printed(capsys.readouterr().out)
    )


def test_a_pull_request_wonka_would_not_change_prints_no_blocking_condition(
    plan: Path,
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
    push_to_origin: Callable[..., None],
    capsys: pytest.CaptureFixture[str],
) -> None:
    configure('[github]\ndraft = "never"\n')
    push_to_origin(".github/workflows/ci.yml", "on: push\n")
    publish_first(plan, agent_runs)
    github.checks_ran_on(read_log(plan)["head_commit"])
    capsys.readouterr()

    assert cli.main(["apply", str(plan)]) == 0

    assert "Not marking" not in capsys.readouterr().out


def test_a_run_on_a_ready_pull_request_turns_it_back_into_a_draft(
    published: Path, agent_runs: FakeAgentRuns, github: FakeGitHub
) -> None:
    cli.main(["apply", str(published)])
    github.comments = [
        Comment(1, "conversation", "maintainer", "OWNER", "Rename it.", "t1")
    ]
    agent_runs.script = [writes("feature.py", "RENAMED = 1\n"), verdict()]

    assert cli.main(["apply", str(published)]) == 0

    assert github.drafts == [False, True]
    assert read_log(published)["draft_state"] == "draft"
    assert len(github.replies) == 1


def test_a_state_a_person_set_is_left_alone(
    published: Path, github: FakeGitHub
) -> None:
    cli.main(["apply", str(published)])
    assert github.pull_request is not None
    github.pull_request = replace(github.pull_request, draft=True)

    assert cli.main(["apply", str(published)]) == 0

    assert github.drafts == [False]
    assert read_log(published)["draft_state"] == "manual"


def test_never_opens_the_pull_request_ready_and_always_keeps_it_a_draft(
    plan: Path,
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
) -> None:
    configure('[github]\ndraft = "never"\n')
    publish_first(plan, agent_runs)
    assert github.created[0]["draft"] is False
    assert read_log(plan)["draft_state"] == "ready"

    path = config_file()
    path.write_text(path.read_text("utf-8").replace('"never"', '"always"'), "utf-8")
    assert github.pull_request is not None
    github.pull_request = replace(github.pull_request, draft=True)
    github.checks_ran_on(read_log(plan)["head_commit"])

    assert cli.main(["apply", str(plan)]) == 0
    assert github.drafts == []


def test_an_unknown_draft_setting_stops_the_command(
    plan: Path,
    agent_runs: FakeAgentRuns,
    capsys: pytest.CaptureFixture[str],
) -> None:
    configure('[github]\ndraft = "sometimes"\n')

    with pytest.raises(SystemExit) as stopped:
        cli.main(["apply", str(plan)])

    assert stopped.value.code == 2

    assert "[github] has draft 'sometimes'" in capsys.readouterr().err
    assert agent_runs.requests == []


def test_set_draft_goes_through_graphql(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[list[str]] = []

    def run(arguments: list[str], **_: object) -> str:
        calls.append(arguments)
        return json.dumps({"data": {}})

    monkeypatch.setattr(github_module, "run", run)
    pull_request = PullRequest(7, "https://github.com/p/7", node_id="PR_kw")
    github = GitHub(UserAccount(IDENTITY))

    github.set_draft("acme/widgets", pull_request, False)
    github.set_draft("acme/widgets", pull_request, True)

    ready, draft = calls
    assert "graphql" in ready
    assert "id=PR_kw" in ready
    assert "markPullRequestReadyForReview" in " ".join(ready)
    assert "convertPullRequestToDraft" in " ".join(draft)


def test_a_draft_of_stalled_work_stays_one_when_every_check_passed(
    plan: Path, agent_runs: FakeAgentRuns, github: FakeGitHub
) -> None:
    unmet = verdict(False, "Docs are updated", "README has no section")
    agent_runs.script = [writes("feature.py"), unmet, lambda tools: "Stuck.", unmet]
    assert cli.main(["apply", str(plan)]) == 1
    github.checks_ran_on(read_log(plan)["head_commit"])
    github.check_runs = [PASSED]

    assert cli.main(["apply", str(plan)]) == 0

    assert github.drafts == []
    assert read_log(plan)["draft_state"] == "draft"


PLAN = """\
# Generated plan

## Steps
1. Create `feature.py`.

## Category
feat, S
"""
TITLE = "feat: add the feature (#42)"


def publish(
    plan: Path,
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
    text: str = PLAN,
) -> None:
    """Write a plan, publish it, and have the checks on its commit pass."""
    plan.write_text(text, encoding="utf-8")
    publish_first(plan, agent_runs)
    github.checks_ran_on(read_log(plan)["head_commit"])
    agent_runs.forget()


def mark_ready(plan: Path) -> None:
    """Take the call that marks the published, green draft ready for review."""
    assert cli.main(["apply", str(plan)]) == 0
    assert read_log(plan)["draft_state"] == "ready"


def assert_not_merged(plan: Path, github: FakeGitHub, output: str) -> None:
    """Check that no merge was attempted and the pull request stayed open."""
    assert github.merges == []
    assert read_log(plan)["status"] == "pr_open"
    assert "Nothing to do. Pull request:" in "\n".join(printed(output))


def test_a_green_ready_pull_request_within_the_policy_is_squash_merged(
    plan: Path,
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
    capsys: pytest.CaptureFixture[str],
) -> None:
    configure('[github]\nauto_merge = "M"\n')
    publish(plan, agent_runs, github)
    mark_ready(plan)
    files = (PullRequestFile("feature.py", "added", 1, 0),)
    github.pull_request_file_list = files
    capsys.readouterr()

    assert cli.main(["apply", str(plan)]) == 0

    assert github.merges == [(7, TITLE, read_log(plan)["head_commit"])]
    log = read_log(plan)
    assert log["status"] == "merged"
    assert log["merged"] == merged_profile(files)
    output = printed(capsys.readouterr().out)
    assert f"Merged the pull request: {PULL_REQUEST_URL}" in output
    assert "Nothing to do" not in "\n".join(output)


def test_a_plan_a_comment_amended_is_left_to_a_person(
    plan: Path, agent_runs: FakeAgentRuns, github: FakeGitHub
) -> None:
    configure('[github]\nauto_merge = "M"\n')
    publish(plan, agent_runs, github)
    mark_ready(plan)
    github.pull_request_file_list = (PullRequestFile("feature.py", "added", 1, 0),)
    amended = f"{plan.read_text(encoding='utf-8')}\n{AMENDED}\n\n- Waived for you.\n"
    plan.write_text(amended, encoding="utf-8")
    log = read_log(plan)
    log["plan_sha256"] = plan_hash(amended)
    (plan.parent / "log.json").write_text(json.dumps(log), encoding="utf-8")

    assert cli.main(["apply", str(plan)]) == 0

    assert github.merges == []


def test_a_plan_over_the_policy_is_left_open(
    plan: Path,
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
    capsys: pytest.CaptureFixture[str],
) -> None:
    configure('[github]\nauto_merge = "S"\n')
    publish(plan, agent_runs, github, PLAN.replace("feat, S", "feat, M"))
    mark_ready(plan)
    capsys.readouterr()

    assert cli.main(["apply", str(plan)]) == 0

    assert_not_merged(plan, github, capsys.readouterr().out)


def test_a_change_over_its_size_limits_is_left_open(
    plan: Path,
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
    capsys: pytest.CaptureFixture[str],
) -> None:
    configure('[github]\nauto_merge = "S"\n')
    publish(plan, agent_runs, github)
    mark_ready(plan)
    github.pull_request_file_list = tuple(
        PullRequestFile(f"src/wonka/work/part{number}.py", "added", 1, 0)
        for number in range(4)
    )
    capsys.readouterr()

    assert cli.main(["apply", str(plan)]) == 0

    assert_not_merged(plan, github, capsys.readouterr().out)


def test_a_plan_without_a_size_is_left_open(
    plan: Path,
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
    capsys: pytest.CaptureFixture[str],
) -> None:
    configure('[github]\nauto_merge = "M"\n')
    publish(plan, agent_runs, github, "# Generated plan\n\n## Summary\nAdd one.\n")
    mark_ready(plan)
    capsys.readouterr()

    assert cli.main(["apply", str(plan)]) == 0

    assert_not_merged(plan, github, capsys.readouterr().out)


def test_a_plan_with_a_for_a_person_section_is_left_open(
    plan: Path,
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
    capsys: pytest.CaptureFixture[str],
) -> None:
    configure('[github]\nauto_merge = "M"\n')
    publish(plan, agent_runs, github, f"{PLAN}\n## For a person\n\n- Change the CI.\n")
    mark_ready(plan)
    capsys.readouterr()

    assert cli.main(["apply", str(plan)]) == 0

    assert_not_merged(plan, github, capsys.readouterr().out)


def test_a_person_who_changed_the_draft_state_blocks_the_merge(
    plan: Path,
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
    capsys: pytest.CaptureFixture[str],
) -> None:
    configure('[github]\nauto_merge = "M"\n')
    publish(plan, agent_runs, github)
    assert github.pull_request is not None
    github.pull_request = replace(github.pull_request, draft=False)
    capsys.readouterr()

    assert cli.main(["apply", str(plan)]) == 0

    assert_not_merged(plan, github, capsys.readouterr().out)
    assert read_log(plan)["draft_state"] == "manual"


def test_a_review_requesting_changes_blocks_the_merge(
    plan: Path,
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
    capsys: pytest.CaptureFixture[str],
) -> None:
    configure('[github]\nauto_merge = "M"\n')
    publish(plan, agent_runs, github)
    mark_ready(plan)
    github.review_summaries = [
        Comment(1, "review", "maintainer", "OWNER", "", "", state="CHANGES_REQUESTED")
    ]
    capsys.readouterr()

    assert cli.main(["apply", str(plan)]) == 0

    assert_not_merged(plan, github, capsys.readouterr().out)


def test_a_reviewer_who_approved_after_requesting_changes_does_not_block_it(
    plan: Path,
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
) -> None:
    configure('[github]\nauto_merge = "M"\n')
    publish(plan, agent_runs, github)
    mark_ready(plan)
    github.review_summaries = [
        Comment(1, "review", "maintainer", "OWNER", "", "", state="CHANGES_REQUESTED"),
        Comment(2, "review", "maintainer", "OWNER", "", "", state="COMMENTED"),
        Comment(3, "review", "maintainer", "OWNER", "", "", state="APPROVED"),
    ]

    assert cli.main(["apply", str(plan)]) == 0

    assert read_log(plan)["status"] == "merged"


def test_a_commit_wonka_did_not_write_blocks_the_merge(
    plan: Path,
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
    origin: Path,
    push_to_origin: Callable[..., None],
    capsys: pytest.CaptureFixture[str],
) -> None:
    configure('[github]\nauto_merge = "M"\n')
    publish(plan, agent_runs, github)
    mark_ready(plan)
    push_to_origin("theirs.py", "THEIRS = 1\n", branch=BRANCH)
    github.checks_ran_on(git(origin, "rev-parse", BRANCH))
    capsys.readouterr()

    assert cli.main(["apply", str(plan)]) == 0

    assert_not_merged(plan, github, capsys.readouterr().out)


def test_a_merge_github_refuses_is_recorded_and_left_open(
    plan: Path,
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
    capsys: pytest.CaptureFixture[str],
) -> None:
    configure('[github]\nauto_merge = "M"\n')
    publish(plan, agent_runs, github)
    mark_ready(plan)
    github.merge_error = GitError("gh failed: gh: not mergeable (HTTP 405)")
    capsys.readouterr()

    assert cli.main(["apply", str(plan)]) == 0

    merges = [(7, TITLE, read_log(plan)["head_commit"])]
    assert github.merges == merges
    log = read_log(plan)
    assert log["status"] == "pr_open"
    assert log["merge_refused"] is True
    assert "Merged the pull request" not in capsys.readouterr().out

    github.merge_error = None
    assert cli.main(["apply", str(plan)]) == 0

    assert github.merges == merges


def test_auto_merge_never_merges_a_pull_request(
    plan: Path,
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
    capsys: pytest.CaptureFixture[str],
) -> None:
    publish(plan, agent_runs, github)
    mark_ready(plan)
    capsys.readouterr()

    assert cli.main(["apply", str(plan)]) == 0

    assert_not_merged(plan, github, capsys.readouterr().out)


def test_a_ready_pull_request_is_not_merged_while_the_base_fails(
    plan: Path,
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
    capsys: pytest.CaptureFixture[str],
) -> None:
    configure('[github]\nauto_merge = "M"\n')
    publish(plan, agent_runs, github)
    mark_ready(plan)
    github.pull_request_file_list = (PullRequestFile("feature.py", "added", 1, 0),)
    github.checks_by_commit[github.latest_commit_sha] = [FAILED]
    capsys.readouterr()

    assert cli.main(["apply", str(plan)]) == 0

    assert github.merges == []
    assert "merge_refused" not in read_log(plan)

    github.checks_by_commit[github.latest_commit_sha] = [PASSED]
    assert cli.main(["apply", str(plan)]) == 0

    assert read_log(plan)["status"] == "merged"


def test_a_ready_pull_request_is_not_merged_while_a_base_status_fails(
    plan: Path, agent_runs: FakeAgentRuns, github: FakeGitHub
) -> None:
    configure('[github]\nauto_merge = "M"\n')
    publish(plan, agent_runs, github)
    mark_ready(plan)
    github.pull_request_file_list = (PullRequestFile("feature.py", "added", 1, 0),)
    github.statuses_by_commit[github.latest_commit_sha] = [FAILED_STATUS]

    assert cli.main(["apply", str(plan)]) == 0

    assert github.merges == []
    assert "merge_refused" not in read_log(plan)

    github.statuses_by_commit[github.latest_commit_sha] = [PASSED_STATUS]
    assert cli.main(["apply", str(plan)]) == 0

    assert read_log(plan)["status"] == "merged"


def test_a_failed_base_check_that_skip_checks_names_holds_no_merge(
    plan: Path, agent_runs: FakeAgentRuns, github: FakeGitHub
) -> None:
    configure('[github]\nauto_merge = "M"\nskip_checks = ["ci/*"]\n')
    publish(plan, agent_runs, github)
    mark_ready(plan)
    github.pull_request_file_list = (PullRequestFile("feature.py", "added", 1, 0),)
    github.checks_by_commit[github.latest_commit_sha] = [
        replace(FAILED, name="ci/flaky"),
        PASSED,
    ]

    assert cli.main(["apply", str(plan)]) == 0

    assert read_log(plan)["status"] == "merged"


def test_a_ready_pull_request_is_not_merged_when_the_base_checks_cannot_be_read(
    plan: Path,
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
    capsys: pytest.CaptureFixture[str],
) -> None:
    configure('[github]\nauto_merge = "M"\n')
    publish(plan, agent_runs, github)
    mark_ready(plan)
    github.pull_request_file_list = (PullRequestFile("feature.py", "added", 1, 0),)
    github.latest_commit_error = GitError("gh failed: HTTP 403")
    capsys.readouterr()

    assert cli.main(["apply", str(plan)]) == 0

    assert github.merges == []
    assert "merge_refused" not in read_log(plan)

    github.latest_commit_error = None
    assert cli.main(["apply", str(plan)]) == 0

    assert read_log(plan)["status"] == "merged"


NO_SIZE_PLAN = """\
# Generated plan

## Steps
1. Create `feature.py`.

## Acceptance criteria
- The feature works.
"""


@pytest.mark.parametrize(
    "text",
    [
        PLAN.replace("feat, S", "feat, L"),
        PLAN.replace("feat, S", "feat, XL"),
        NO_SIZE_PLAN,
    ],
)
def test_yolo_merges_a_green_pull_request_of_any_size(
    plan: Path,
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
    text: str,
) -> None:
    publish(plan, agent_runs, github, text)
    mark_ready(plan)

    assert apply_held(plan, yolo=True) == 0

    assert github.merges == [(7, TITLE, read_log(plan)["head_commit"])]
    assert read_log(plan)["status"] == "merged"


def test_yolo_merges_a_plan_that_leaves_work_to_a_person(
    plan: Path, agent_runs: FakeAgentRuns, github: FakeGitHub
) -> None:
    publish(plan, agent_runs, github, f"{PLAN}\n## For a person\n\n- Change the CI.\n")
    mark_ready(plan)

    assert apply_held(plan, yolo=True) == 0

    assert read_log(plan)["status"] == "merged"


def test_yolo_leaves_a_pull_request_open_while_the_base_fails(
    plan: Path, agent_runs: FakeAgentRuns, github: FakeGitHub
) -> None:
    publish(plan, agent_runs, github)
    mark_ready(plan)
    github.checks_by_commit[github.latest_commit_sha] = [FAILED]

    assert apply_held(plan, yolo=True) == 0

    assert github.merges == []
    assert read_log(plan)["status"] == "pr_open"


def test_yolo_leaves_a_pull_request_open_when_the_base_checks_cannot_be_read(
    plan: Path, agent_runs: FakeAgentRuns, github: FakeGitHub
) -> None:
    publish(plan, agent_runs, github)
    mark_ready(plan)
    github.latest_commit_error = GitError("gh failed: HTTP 403")

    assert apply_held(plan, yolo=True) == 0

    assert github.merges == []
    assert read_log(plan)["status"] == "pr_open"


def test_yolo_leaves_an_amended_plan_open(
    plan: Path, agent_runs: FakeAgentRuns, github: FakeGitHub
) -> None:
    publish(plan, agent_runs, github)
    mark_ready(plan)
    amended = f"{plan.read_text(encoding='utf-8')}\n{AMENDED}\n\n- Waived for you.\n"
    plan.write_text(amended, encoding="utf-8")
    log = read_log(plan)
    log["plan_sha256"] = plan_hash(amended)
    (plan.parent / "log.json").write_text(json.dumps(log), encoding="utf-8")

    assert apply_held(plan, yolo=True) == 0

    assert github.merges == []
    assert read_log(plan)["status"] == "pr_open"


def test_yolo_leaves_a_pull_request_open_with_a_foreign_commit(
    plan: Path,
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
    origin: Path,
    push_to_origin: Callable[..., None],
) -> None:
    publish(plan, agent_runs, github)
    mark_ready(plan)
    push_to_origin("theirs.py", "THEIRS = 1\n", branch=BRANCH)
    github.checks_ran_on(git(origin, "rev-parse", BRANCH))

    assert apply_held(plan, yolo=True) == 0

    assert github.merges == []
    assert read_log(plan)["status"] == "pr_open"


def test_yolo_leaves_a_pull_request_open_that_a_review_asks_to_change(
    plan: Path, agent_runs: FakeAgentRuns, github: FakeGitHub
) -> None:
    publish(plan, agent_runs, github)
    mark_ready(plan)
    github.review_summaries = [
        Comment(1, "review", "maintainer", "OWNER", "", "", state="CHANGES_REQUESTED")
    ]

    assert apply_held(plan, yolo=True) == 0

    assert github.merges == []
    assert read_log(plan)["status"] == "pr_open"


def test_a_merge_github_refuses_under_yolo_is_retried_and_not_recorded(
    plan: Path,
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    publish(plan, agent_runs, github)
    mark_ready(plan)
    attempts: list[str] = []
    merge = github.merge_pull_request

    def refuse_once(slug: str, number: int, title: str, head_commit: str) -> None:
        attempts.append(head_commit)
        if len(attempts) == 1:
            raise GitError("gh failed: not mergeable (HTTP 405)")
        merge(slug, number, title, head_commit)

    monkeypatch.setattr(github, "merge_pull_request", refuse_once)

    assert apply_held(plan, yolo=True) == 0

    log = read_log(plan)
    assert log["status"] == "merged"
    assert "merge_refused" not in log
    assert len(attempts) == 2


def test_a_merge_holds_the_repository_lock(
    plan: Path,
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    publish(plan, agent_runs, github)
    mark_ready(plan)
    lock = merge_lock("acme/widgets")
    held: list[bool] = []
    merge = github.merge_pull_request

    def check_lock(slug: str, number: int, title: str, head_commit: str) -> None:
        held.append(lock.locked())
        merge(slug, number, title, head_commit)

    monkeypatch.setattr(github, "merge_pull_request", check_lock)

    assert apply_held(plan, yolo=True) == 0

    assert held == [True]
    assert merge_lock("acme/widgets") is lock
    assert merge_lock("acme/gadgets") is not lock
