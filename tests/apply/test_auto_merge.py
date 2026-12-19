from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from subprocess import CompletedProcess
from typing import Any

import pytest
from fake_github import FAILED, FAILED_STATUS, PASSED, PASSED_STATUS, FakeGitHub
from helpers import (
    BRANCH,
    PULL_REQUEST_URL,
    FakeAgentRuns,
    StoredPlan,
    configure,
    failed,
    git,
    printed,
    publish_first,
    read_log,
    stored_history,
    verdict,
    write_log,
    writes,
)

from wonka import cli
from wonka.apply.command import plan_hash
from wonka.git import Check, Comment, GitError, PullRequestFile
from wonka.plan.sections import AMENDED
from wonka.profiles import merged_profile
from wonka.settings import workspace_store


def test_no_checks_in_a_repository_with_workflows_waits_for_ci(
    plan: StoredPlan,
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
    plan: StoredPlan, agent_runs: FakeAgentRuns, github: FakeGitHub
) -> None:
    configure('[github]\nauto_merge = "M"\n')
    publish(plan, agent_runs, github)

    mark_ready(plan)
    assert github.drafts == [False]

    assert cli.main(["apply", str(plan)]) == 0

    assert github.merges == [(7, TITLE, read_log(plan)["head_commit"])]
    assert read_log(plan)["status"] == "merged"


def test_a_head_pushed_after_the_clone_was_updated_is_not_merged(
    plan: StoredPlan,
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
    plan: StoredPlan,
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
    plan: StoredPlan,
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
    write_log(plan.parent, log)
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
    plan: StoredPlan,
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
    plan: StoredPlan,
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


PLAN = """\
# Generated plan

## Steps
1. Create `feature.py`.

## Category
feat, S
"""


USAGE = {"input_tokens": 5, "output_tokens": 5}
TITLE = "feat: add the feature (#42)"


def publish(
    plan: StoredPlan,
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
    text: str = PLAN,
) -> None:
    """Write a plan, publish it, and have the checks on its commit pass."""
    plan.write_text(text, encoding="utf-8")
    publish_first(plan, agent_runs)
    github.checks_ran_on(read_log(plan)["head_commit"])
    agent_runs.forget()


def mark_ready(plan: StoredPlan) -> None:
    """Take the call that marks the published, green draft ready for review."""
    assert cli.main(["apply", str(plan)]) == 0
    assert read_log(plan)["draft_state"] == "ready"


def assert_not_merged(plan: StoredPlan, github: FakeGitHub, output: str) -> None:
    """Check that no merge was attempted and the pull request stayed open."""
    assert github.merges == []
    assert read_log(plan)["status"] == "pr_open"
    assert "Nothing to do. Pull request:" in "\n".join(printed(output))


def test_a_green_ready_pull_request_within_the_policy_is_squash_merged(
    plan: StoredPlan,
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
    capsys: pytest.CaptureFixture[str],
) -> None:
    configure('[github]\nauto_merge = "M"\n')
    publish(plan, agent_runs, github)
    mark_ready(plan)
    files = (PullRequestFile("feature.py", "added", 1, 0),)
    github.pull_request_file_list = files
    spent = read_log(plan)
    spent["planning"] = [{"model": "anthropic:opus", "usage": {"opus": USAGE}}]
    write_log(plan, spent)
    capsys.readouterr()

    assert cli.main(["apply", str(plan)]) == 0

    assert github.merges == [(7, TITLE, read_log(plan)["head_commit"])]
    log = read_log(plan)
    assert log["status"] == "merged"
    assert log["merged"] == merged_profile(files)
    output = printed(capsys.readouterr().out)
    assert f"Merged the pull request: {PULL_REQUEST_URL}" in output
    assert "Nothing to do" not in "\n".join(output)
    # The merge is recorded at once: its history, and the issue closed.
    history = stored_history(workspace_store(), "acme")
    assert {(row.number, row.outcome) for row in history} == {(42, "merged")}
    assert log["issue_closed"] is True


def test_a_plan_a_comment_amended_is_left_to_a_person(
    plan: StoredPlan, agent_runs: FakeAgentRuns, github: FakeGitHub
) -> None:
    configure('[github]\nauto_merge = "M"\n')
    publish(plan, agent_runs, github)
    mark_ready(plan)
    github.pull_request_file_list = (PullRequestFile("feature.py", "added", 1, 0),)
    amended = f"{plan.read_text(encoding='utf-8')}\n{AMENDED}\n\n- Waived for you.\n"
    plan.write_text(amended, encoding="utf-8")
    log = read_log(plan)
    log["plan_sha256"] = plan_hash(amended)
    write_log(plan.parent, log)

    assert cli.main(["apply", str(plan)]) == 0

    assert github.merges == []


@pytest.mark.parametrize(
    "text",
    [PLAN.replace("feat, S", "feat, L"), "# Generated plan\n\n## Summary\nAdd one.\n"],
    ids=["a larger plan size", "no plan size"],
)
def test_the_measured_change_not_the_plan_size_decides_the_merge(
    plan: StoredPlan, agent_runs: FakeAgentRuns, github: FakeGitHub, text: str
) -> None:
    configure('[github]\nauto_merge = "S"\n')
    github.pull_request_file_list = (PullRequestFile("feature.py", "added", 1, 0),)
    publish(plan, agent_runs, github, text)
    mark_ready(plan)

    assert cli.main(["apply", str(plan)]) == 0

    assert github.merges == [(7, TITLE, read_log(plan)["head_commit"])]


def test_a_change_over_the_policy_is_left_open(
    plan: StoredPlan,
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
    capsys: pytest.CaptureFixture[str],
) -> None:
    configure('[github]\nauto_merge = "S"\n')
    github.pull_request_file_list = tuple(
        PullRequestFile(f"src/wonka/work/part{number}.py", "added", 1, 0)
        for number in range(4)
    )
    publish(plan, agent_runs, github)
    mark_ready(plan)
    capsys.readouterr()

    assert cli.main(["apply", str(plan)]) == 0

    assert_not_merged(plan, github, capsys.readouterr().out)
    assert read_log(plan)["measured"] == {
        "commit": read_log(plan)["head_commit"],
        "size": "M",
    }


def test_tests_do_not_count_toward_the_size_merged(
    plan: StoredPlan, agent_runs: FakeAgentRuns, github: FakeGitHub
) -> None:
    configure('[github]\nauto_merge = "S"\n')
    github.pull_request_file_list = (
        PullRequestFile("feature.py", "added", 60, 0),
        PullRequestFile("tests/test_feature.py", "added", 120, 0),
    )
    publish(plan, agent_runs, github)
    mark_ready(plan)

    assert cli.main(["apply", str(plan)]) == 0

    assert len(github.merges) == 1


def test_a_plan_with_a_for_a_person_section_is_left_open(
    plan: StoredPlan,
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


def test_auto_merge_yolo_merges_any_size(
    plan: StoredPlan,
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
    capsys: pytest.CaptureFixture[str],
) -> None:
    configure('[github]\nauto_merge = "yolo"\n')
    publish(plan, agent_runs, github, PLAN.replace("feat, S", "feat, XL"))
    mark_ready(plan)
    github.pull_request_file_list = tuple(
        PullRequestFile(f"src/wonka/work/part{number}.py", "added", 100, 0)
        for number in range(10)
    )
    capsys.readouterr()

    assert cli.main(["apply", str(plan)]) == 0

    assert github.merges == [(7, TITLE, read_log(plan)["head_commit"])]
    log = read_log(plan)
    assert log["status"] == "merged"


def test_auto_merge_yolo_skips_for_a_person(
    plan: StoredPlan,
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
    capsys: pytest.CaptureFixture[str],
) -> None:
    configure('[github]\nauto_merge = "yolo"\n')
    publish(plan, agent_runs, github, f"{PLAN}\n## For a person\n\n- Change the CI.\n")
    mark_ready(plan)
    capsys.readouterr()

    assert cli.main(["apply", str(plan)]) == 0

    assert github.merges == [(7, TITLE, read_log(plan)["head_commit"])]
    log = read_log(plan)
    assert log["status"] == "merged"


def test_a_person_who_changed_the_draft_state_blocks_the_merge(
    plan: StoredPlan,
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
    plan: StoredPlan,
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
    plan: StoredPlan,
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
    plan: StoredPlan,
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
    plan: StoredPlan,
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
    plan: StoredPlan,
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
    plan: StoredPlan,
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
    plan: StoredPlan, agent_runs: FakeAgentRuns, github: FakeGitHub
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
    plan: StoredPlan, agent_runs: FakeAgentRuns, github: FakeGitHub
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


@pytest.mark.parametrize(
    ("base", "merged"),
    [
        pytest.param([FAILED], True, id="another-check-failed"),
        pytest.param([], True, id="required-missing"),
        pytest.param([replace(FAILED, name="ci/build")], False, id="required-failed"),
    ],
)
def test_only_a_failed_required_check_on_the_base_holds_the_merge(
    plan: StoredPlan,
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
    base: list[Check],
    merged: bool,
) -> None:
    configure('[github]\nauto_merge = "M"\nrequired_checks = ["ci/*"]\n')
    publish(plan, agent_runs, github)
    github.check_runs = [replace(PASSED, name="ci/build"), FAILED]
    mark_ready(plan)
    github.pull_request_file_list = (PullRequestFile("feature.py", "added", 1, 0),)
    github.checks_by_commit[github.latest_commit_sha] = base

    assert cli.main(["apply", str(plan)]) == 0

    assert bool(github.merges) is merged


def test_a_ready_pull_request_is_not_merged_when_the_base_checks_cannot_be_read(
    plan: StoredPlan,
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
