from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path

import pytest
from fake_github import (
    FAILED,
    FAILED_STATUS,
    PASSED,
    PASSED_STATUS,
    RUNNING,
    SKIPPED,
    FakeGitHub,
)
from helpers import (
    BRANCH,
    PULL_REQUEST_URL,
    FakeAgentRuns,
    StoredPlan,
    config_file,
    configure,
    git,
    publish_first,
    read_log,
    subjects,
    verdict,
    write_log,
    writes,
)

from wonka import cli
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


@pytest.fixture
def published(
    plan: StoredPlan, agent_runs: FakeAgentRuns, github: FakeGitHub
) -> StoredPlan:
    """A plan whose draft pull request is open, with checks on Wonka's commit."""
    publish_first(plan, agent_runs)
    github.checks_ran_on(read_log(plan)["head_commit"])
    agent_runs.forget()
    return plan


def test_a_draft_is_marked_ready_once_every_check_passed(
    published: StoredPlan, github: FakeGitHub, capsys: pytest.CaptureFixture[str]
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


def fix_ci(plan: StoredPlan, agent_runs: FakeAgentRuns, github: FakeGitHub) -> None:
    """Have a run fix a failed check, leaving the draft two commits long."""
    github.check_runs = [FAILED]
    github.logs = {3: "feature.py:1:1: E501 line too long"}
    agent_runs.script = [writes("feature.py", "VALUE = 2\n"), verdict()]
    assert cli.main(["apply", str(plan)]) == 0
    github.checks_ran_on(read_log(plan)["head_commit"])
    github.check_runs = [PASSED]
    agent_runs.forget()


def test_marking_ready_squashes_the_commits_once(
    published: StoredPlan, agent_runs: FakeAgentRuns, github: FakeGitHub, origin: Path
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
    published: StoredPlan,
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
    published: StoredPlan, agent_runs: FakeAgentRuns, github: FakeGitHub, origin: Path
) -> None:
    first = read_log(published)["head_commit"]
    fix_ci(published, agent_runs, github)
    github.checks_ran_on(first)

    assert cli.main(["apply", str(published)]) == 0

    assert github.drafts == [False]
    assert len(subjects(origin)) == 2
    assert read_log(published)["squashed"] is True


def test_squash_false_keeps_every_commit(
    published: StoredPlan, agent_runs: FakeAgentRuns, github: FakeGitHub, origin: Path
) -> None:
    configure("[github]\nsquash = false\n")
    fix_ci(published, agent_runs, github)

    assert cli.main(["apply", str(published)]) == 0

    assert github.drafts == [False]
    assert len(subjects(origin)) == 2


@pytest.mark.parametrize("checks", [[PASSED, RUNNING], [PASSED, FAILED]])
def test_a_draft_stays_one_while_a_check_runs_or_failed(
    published: StoredPlan, github: FakeGitHub, checks: list[Check]
) -> None:
    github.check_runs = checks

    cli.main(["apply", str(published)])

    assert False not in github.drafts
    assert read_log(published)["draft_state"] == "draft"


def test_a_draft_whose_only_check_is_a_passing_status_is_marked_ready(
    published: StoredPlan, github: FakeGitHub
) -> None:
    github.check_statuses = [PASSED_STATUS]

    assert cli.main(["apply", str(published)]) == 0

    assert github.drafts == [False]
    assert read_log(published)["draft_state"] == "ready"


def test_a_failed_status_on_the_head_keeps_the_draft_and_blocks_the_merge(
    published: StoredPlan, agent_runs: FakeAgentRuns, github: FakeGitHub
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


def test_a_run_on_a_ready_pull_request_turns_it_back_into_a_draft(
    published: StoredPlan, agent_runs: FakeAgentRuns, github: FakeGitHub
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


@pytest.mark.parametrize(
    ("draft", "checks", "said"),
    [
        (False, [PASSED], "Waiting for review: "),
        (True, [PASSED], "Nothing to do. Pull request: "),
        (
            False,
            [FAILED],
            f"Waiting for a person: 1 CI check(s) still fail after Wonka worked "
            f"on them: {FAILED.name}. Re-run them or push a commit. Pull request: ",
        ),
    ],
)
def test_only_a_ready_pull_request_with_passed_checks_waits_for_review(
    draft: bool,
    checks: list[Check],
    said: str,
    published: StoredPlan,
    github: FakeGitHub,
    capsys: pytest.CaptureFixture[str],
) -> None:
    configure('[github]\ndraft = "always"\n')
    github.check_runs = checks
    assert github.pull_request is not None
    github.pull_request = replace(github.pull_request, draft=draft)
    log = read_log(published)
    # A failed check was worked on already, so it starts no run.
    log["ci_reviewed_commit"] = github.pull_request.head_commit
    write_log(published, log)
    capsys.readouterr()

    assert cli.main(["apply", str(published)]) == 0

    assert capsys.readouterr().out.splitlines()[-1] == f"{said}{PULL_REQUEST_URL}"


def test_a_state_a_person_set_is_left_alone(
    published: StoredPlan, github: FakeGitHub, capsys: pytest.CaptureFixture[str]
) -> None:
    cli.main(["apply", str(published)])
    assert github.pull_request is not None
    github.pull_request = replace(github.pull_request, draft=True)
    capsys.readouterr()

    assert cli.main(["apply", str(published)]) == 0

    assert github.drafts == [False]
    assert read_log(published)["draft_state"] == "manual"
    assert (
        "Not marking the pull request ready: a person changed its draft state, "
        "so marking it ready is left to them." in capsys.readouterr().out
    )


def test_a_change_github_applied_but_reported_as_failed_stays_wonkas(
    published: StoredPlan, agent_runs: FakeAgentRuns, github: FakeGitHub
) -> None:
    cli.main(["apply", str(published)])
    github.comments = [
        Comment(1, "conversation", "maintainer", "OWNER", "Rename it.", "t1")
    ]
    github.write_failures["draft"] = GitError("gh failed: gh: HTTP 502")
    with pytest.raises(SystemExit):
        cli.main(["apply", str(published)])
    assert github.drafts == [False, True]
    assert github.pull_request is not None
    assert github.pull_request.draft
    del github.write_failures["draft"]
    agent_runs.script = [writes("feature.py", "RENAMED = 1\n"), verdict()]

    assert cli.main(["apply", str(published)]) == 0

    log = read_log(published)
    assert (log["draft_state"], log.get("draft_pending")) == ("draft", None)
    github.checks_ran_on(log["head_commit"])
    assert cli.main(["apply", str(published)]) == 0
    assert github.drafts == [False, True, False]
    assert read_log(published)["draft_state"] == "ready"


def test_never_opens_the_pull_request_ready_and_always_keeps_it_a_draft(
    plan: StoredPlan,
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
    plan: StoredPlan,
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
    plan: StoredPlan, agent_runs: FakeAgentRuns, github: FakeGitHub
) -> None:
    unmet = verdict(False, "Docs are updated", "README has no section")
    agent_runs.script = [writes("feature.py"), unmet, lambda tools: "Stuck.", unmet]
    assert cli.main(["apply", str(plan)]) == 1
    github.checks_ran_on(read_log(plan)["head_commit"])
    github.check_runs = [PASSED]

    assert cli.main(["apply", str(plan)]) == 0

    assert github.drafts == []
    assert read_log(plan)["draft_state"] == "draft"


QUEUE_PLAN = """\
# Generated plan

## Steps
1. Create `feature.py`.

## Category
feat, S
"""


def ready_to_merge(
    plan: StoredPlan, agent_runs: FakeAgentRuns, github: FakeGitHub
) -> str:
    """Publish a small plan, mark its green draft ready, and return its head."""
    configure('[github]\nauto_merge = "M"\n')
    plan.write_text(QUEUE_PLAN, encoding="utf-8")
    publish_first(plan, agent_runs)
    head = read_log(plan)["head_commit"]
    github.checks_ran_on(head)
    assert cli.main(["apply", str(plan)]) == 0
    assert read_log(plan)["draft_state"] == "ready"
    return read_log(plan)["head_commit"]


def test_a_base_branch_with_a_merge_queue_gets_the_pull_request_queued(
    plan: StoredPlan,
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
    capsys: pytest.CaptureFixture[str],
) -> None:
    head = ready_to_merge(plan, agent_runs, github)
    github.queue_branches = {"main"}
    capsys.readouterr()

    assert cli.main(["apply", str(plan)]) == 0

    assert github.queued == [(7, head)]
    assert github.merges == []
    log = read_log(plan)
    assert log["status"] == "pr_open"
    assert "merged" not in log
    assert log["merge_queue"] == {"queued": True, "heads": [head], "removals": []}
    assert (
        "Added the pull request to the merge queue: "
        "https://github.com/acme/widgets/pull/7" in capsys.readouterr().out
    )


def test_a_base_branch_without_a_queue_is_still_squash_merged(
    plan: StoredPlan, agent_runs: FakeAgentRuns, github: FakeGitHub
) -> None:
    head = ready_to_merge(plan, agent_runs, github)
    github.queue_branches = {"release"}

    assert cli.main(["apply", str(plan)]) == 0

    assert github.queued == []
    assert github.merges == [(7, "feat: add the feature (#42)", head)]
    log = read_log(plan)
    assert log["status"] == "merged"
    assert "merge_queue" not in log


def test_a_queue_that_cannot_be_looked_up_gets_the_direct_merge(
    plan: StoredPlan, agent_runs: FakeAgentRuns, github: FakeGitHub
) -> None:
    head = ready_to_merge(plan, agent_runs, github)
    github.queue_lookup_error = GitError("gh failed: GraphQL: no field mergeQueue")

    assert cli.main(["apply", str(plan)]) == 0

    assert github.queued == []
    assert github.merges == [(7, "feat: add the feature (#42)", head)]


def test_a_draft_is_never_queued(
    plan: StoredPlan, agent_runs: FakeAgentRuns, github: FakeGitHub
) -> None:
    ready_to_merge(plan, agent_runs, github)
    github.queue_branches = {"main"}
    assert github.pull_request is not None
    github.pull_request = replace(github.pull_request, draft=True)

    assert cli.main(["apply", str(plan)]) == 0

    assert github.queued == []
    log = read_log(plan)
    assert log["draft_state"] == "manual"
    assert "merge_queue" not in log


def test_a_refusal_to_queue_is_printed_with_githubs_message_and_not_retried(
    plan: StoredPlan,
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
    capsys: pytest.CaptureFixture[str],
) -> None:
    head = ready_to_merge(plan, agent_runs, github)
    github.queue_branches = {"main"}
    github.enqueue_error = GitError(
        "gh failed: GraphQL: Pull request is not in a mergeable state"
    )
    capsys.readouterr()

    assert cli.main(["apply", str(plan)]) == 0

    assert (
        "GitHub refused to add the pull request to the merge queue: gh failed: "
        "GraphQL: Pull request is not in a mergeable state" in capsys.readouterr().err
    )
    log = read_log(plan)
    assert log["merge_refused"] is True
    assert "merge_queue" not in log

    github.enqueue_error = None
    assert cli.main(["apply", str(plan)]) == 0

    assert github.queued == [(7, head)]
    assert github.merges == []
