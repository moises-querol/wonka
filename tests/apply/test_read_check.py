from __future__ import annotations

import json
from pathlib import Path

import pytest
from fake_github import PASSED, FakeGitHub
from helpers import (
    BRANCH,
    FakeAgentRuns,
    commit_file,
    configure,
    git,
    publish_first,
    read_log,
)

from wonka import cli
from wonka.apply.read_check import (
    STATUS_DESCRIPTIONS,
    STILL_OPEN,
    changed_parts,
    hide,
    words,
)
from wonka.bot import IDENTITY
from wonka.git import (
    Check,
    Comment,
    GitError,
    GitHub,
    PullRequestFile,
    UserAccount,
)
from wonka.git import github as github_module


@pytest.fixture
def checked(plan: Path, agent_runs: FakeAgentRuns, github: FakeGitHub) -> Path:
    """A green draft whose read check was planted by the call after publishing."""
    configure('[github]\nread_check = true\nauto_merge = "M"\n')
    publish_first(plan, agent_runs)
    github.check_runs = [PASSED]
    github.checks_ran_on(read_log(plan)["head_commit"])
    github.pull_request_file_list = (PullRequestFile("feature.py", "added", 1, 0),)
    assert cli.main(["apply", str(plan)]) == 0
    return plan


def reply(
    identifier: int,
    body: str,
    association: str = "OWNER",
    in_reply_to: int | None = None,
) -> Comment:
    kind = "review_comment" if in_reply_to else "conversation"
    return Comment(
        identifier,
        kind,
        "maintainer",
        association,
        body,
        f"t{identifier}",
        in_reply_to=in_reply_to,
    )


def push_to_branch(tmp_path: Path, origin: Path, *, rebase: bool) -> str:
    """Push a change of the branch, or only rebase it onto a newer main."""
    other = tmp_path / "pusher"
    git(tmp_path, "clone", str(origin), str(other))
    if rebase:
        commit_file(other, "other.py", "OTHER = 1\n")
        git(other, "push", "origin", "main")
    git(other, "switch", BRANCH)
    if rebase:
        git(other, "rebase", "main")
        git(other, "push", "--force", "origin", BRANCH)
    else:
        commit_file(other, "feature.py", "VALUE = 3\n")
        git(other, "push", "origin", BRANCH)
    return git(other, "rev-parse", "HEAD")


def test_off_by_default_marks_the_green_draft_ready_without_comments(
    plan: Path, agent_runs: FakeAgentRuns, github: FakeGitHub
) -> None:
    publish_first(plan, agent_runs)
    github.check_runs = [PASSED]
    github.checks_ran_on(read_log(plan)["head_commit"])

    assert cli.main(["apply", str(plan)]) == 0

    assert github.drafts == [False]
    assert github.reviews_posted == []
    assert "read_check" not in read_log(plan)
    assert github.statuses_set == []


def test_a_green_draft_gets_a_word_hidden_in_a_review_comment(
    checked: Path, github: FakeGitHub, capsys: pytest.CaptureFixture[str]
) -> None:
    log = read_log(checked)
    state = log["read_check"]
    [(number, commit, comments)] = github.reviews_posted
    assert (number, commit) == (7, log["head_commit"])
    [(path, line, body)] = comments
    assert (path, line) == ("feature.py", 1)
    assert state["word"] in words(body)
    assert state["word"] not in words(state["text"])
    assert state["head"] == log["head_commit"]
    assert github.drafts == []
    assert github.merges == []
    assert "Waiting for a person to pass the read check." in capsys.readouterr().out

    assert cli.main(["apply", str(checked)]) == 0

    assert len(github.reviews_posted) == 1
    assert github.drafts == []


def statuses_on(github: FakeGitHub, head: str) -> list[str]:
    """The states of the read check status Wonka set on a head, in order."""
    return [
        state
        for commit, state, _, context in github.statuses_set
        if commit == head and context == "wonka/read-check"
    ]


def test_planting_the_word_sets_a_pending_status_that_hides_it(
    checked: Path, github: FakeGitHub
) -> None:
    log = read_log(checked)
    state = log["read_check"]
    assert github.statuses_set == [
        (
            log["head_commit"],
            "pending",
            STATUS_DESCRIPTIONS["pending"],
            "wonka/read-check",
        )
    ]
    for description in STATUS_DESCRIPTIONS.values():
        assert state["word"] not in words(description)
        assert not any(str(comment) in description for comment in state["comments"])
    assert state["status"] == {"head": log["head_commit"], "state": "pending"}

    assert cli.main(["apply", str(checked)]) == 0

    # GitHub took the status already, so the next call sets none.
    assert len(github.statuses_set) == 1


def test_a_trusted_reply_sets_the_status_to_success(
    checked: Path, github: FakeGitHub
) -> None:
    head = read_log(checked)["head_commit"]
    github.comments = [reply(1, read_log(checked)["read_check"]["word"])]

    assert cli.main(["apply", str(checked)]) == 0

    assert statuses_on(github, head) == ["pending", "success"]
    assert github.statuses_set[-1][2] == STATUS_DESCRIPTIONS["success"]


def test_a_status_github_refuses_is_printed_and_set_by_a_later_call(
    checked: Path, github: FakeGitHub, capsys: pytest.CaptureFixture[str]
) -> None:
    head = read_log(checked)["head_commit"]
    github.comments = [reply(1, read_log(checked)["read_check"]["word"])]
    github.write_failures["status"] = GitError("gh failed: HTTP 403")
    capsys.readouterr()

    assert cli.main(["apply", str(checked)]) == 0

    assert "Could not set the read check's commit status" in capsys.readouterr().err
    state = read_log(checked)["read_check"]
    assert "confirmed" in state
    assert state["status"]["state"] == "pending"
    # The failed write held back nothing else the call does.
    assert github.drafts == [False]

    del github.write_failures["status"]
    assert cli.main(["apply", str(checked)]) == 0

    assert statuses_on(github, head) == ["pending", "success"]


def test_a_trusted_reply_with_the_word_marks_ready_and_merges(
    checked: Path, github: FakeGitHub
) -> None:
    word = read_log(checked)["read_check"]["word"]
    head = read_log(checked)["head_commit"]
    github.comments = [reply(1, f"Read it: {word.upper()}!")]

    assert cli.main(["apply", str(checked)]) == 0

    log = read_log(checked)
    assert log["read_check"]["confirmed"] == {
        "by": "maintainer",
        "head": head,
        "comment": 1,
    }
    assert github.drafts == [False]
    # The reply asked for no change, so it started no run.
    assert len(log["runs"]) == 1

    assert cli.main(["apply", str(checked)]) == 0

    assert github.merges == [(7, "feat: add the feature (#42)", head)]


def test_a_reply_without_the_word_is_told_the_check_is_open(
    checked: Path, agent_runs: FakeAgentRuns, github: FakeGitHub
) -> None:
    agent_runs.model.answers["triage.md"] = "1: skip"
    state = read_log(checked)["read_check"]
    github.comments = [reply(1, "Looks fine to me.", in_reply_to=state["comment"])]

    assert cli.main(["apply", str(checked)]) == 0
    assert cli.main(["apply", str(checked)]) == 0

    [(number, thread, body)] = github.thread_replies
    assert (number, thread) == (7, state["comment"])
    assert STILL_OPEN in body
    assert state["word"] not in words(body)
    assert "confirmed" not in read_log(checked)["read_check"]
    assert github.drafts == []
    assert github.merges == []


def test_an_untrusted_reply_with_the_word_leaves_the_draft(
    checked: Path, github: FakeGitHub
) -> None:
    state = read_log(checked)["read_check"]
    github.comments = [
        reply(1, state["word"], association="NONE", in_reply_to=state["comment"])
    ]

    assert cli.main(["apply", str(checked)]) == 0

    [(_, _, body)] = github.thread_replies
    assert STILL_OPEN in body
    assert "confirmed" not in read_log(checked)["read_check"]
    assert github.drafts == []


def test_a_push_that_changes_the_diff_replaces_the_word(
    checked: Path, github: FakeGitHub, origin: Path, tmp_path: Path
) -> None:
    old = read_log(checked)["read_check"]
    github.comments = [reply(1, old["word"])]
    assert cli.main(["apply", str(checked)]) == 0
    assert "confirmed" in read_log(checked)["read_check"]

    pushed = push_to_branch(tmp_path, origin, rebase=False)
    github.checks_ran_on(pushed)
    github.comments = []
    assert cli.main(["apply", str(checked)]) == 0

    assert github.review_comment_edits == [(old["comment"], old["text"])]
    new = read_log(checked)["read_check"]
    assert "confirmed" not in new
    assert new["patch_id"] != old["patch_id"]
    assert len(github.reviews_posted) == 2
    assert new["word"] in words(github.reviews_posted[1][2][0][2])
    assert len(github.merges) == 0
    assert "success" not in statuses_on(github, pushed)
    assert statuses_on(github, pushed)[-1] == "pending"


def test_a_diff_changing_push_is_pending_before_ci_passes_again(
    checked: Path, github: FakeGitHub, origin: Path, tmp_path: Path
) -> None:
    github.comments = [reply(1, read_log(checked)["read_check"]["word"])]
    assert cli.main(["apply", str(checked)]) == 0

    pushed = push_to_branch(tmp_path, origin, rebase=False)
    github.checks_ran_on(pushed)
    github.check_runs = [Check(3, "tests", "in_progress", None)]
    assert cli.main(["apply", str(checked)]) == 0

    assert "read_check" not in read_log(checked)
    assert statuses_on(github, pushed) == ["pending"]


def test_a_push_that_only_updates_the_base_keeps_the_word(
    checked: Path,
    github: FakeGitHub,
    origin: Path,
    tmp_path: Path,
) -> None:
    old = read_log(checked)["read_check"]
    github.comments = [reply(1, old["word"])]
    head = read_log(checked)["head_commit"]

    rebased = push_to_branch(tmp_path, origin, rebase=True)
    github.checks_ran_on(rebased)
    assert cli.main(["apply", str(checked)]) == 0

    state = read_log(checked)["read_check"]
    assert github.review_comment_edits == []
    assert state["word"] == old["word"]
    assert state["patch_id"] == old["patch_id"]
    assert state["head"] == rebased
    assert state["confirmed"]["head"] == rebased != head
    assert len(github.reviews_posted) == 1
    assert statuses_on(github, rebased) == ["success"]


def test_a_base_only_update_of_an_open_check_leaves_the_new_head_pending(
    checked: Path, github: FakeGitHub, origin: Path, tmp_path: Path
) -> None:
    rebased = push_to_branch(tmp_path, origin, rebase=True)
    github.checks_ran_on(rebased)

    assert cli.main(["apply", str(checked)]) == 0

    assert statuses_on(github, rebased) == ["pending"]
    assert len(github.reviews_posted) == 1


def test_comments_github_refuses_leave_no_word_and_are_posted_later(
    plan: Path,
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
    capsys: pytest.CaptureFixture[str],
) -> None:
    configure("[github]\nread_check = true\n")
    publish_first(plan, agent_runs)
    github.check_runs = [PASSED]
    github.checks_ran_on(read_log(plan)["head_commit"])
    github.write_failures["review"] = GitError("gh failed: HTTP 422")

    assert cli.main(["apply", str(plan)]) == 0

    assert "Could not post the read check's comments" in capsys.readouterr().out
    assert "read_check" not in read_log(plan)
    assert github.drafts == []

    del github.write_failures["review"]
    assert cli.main(["apply", str(plan)]) == 0

    assert len(github.reviews_posted) == 1
    assert "read_check" in read_log(plan)


def test_changed_parts_take_the_first_added_line_of_each_hunk() -> None:
    diff = (
        "diff --git a/a.py b/a.py\n--- a/a.py\n+++ b/a.py\n"
        "@@ -1,2 +1,3 @@\n keep\n--- removed\n+added\n"
        "@@ -10 +11,0 @@\n-gone\n"
        "diff --git a/b.py b/b.py\n--- /dev/null\n+++ b/b.py\n@@ -0,0 +1 @@\n+new\n"
    )

    parts = changed_parts(diff)

    assert [(part.path, part.line) for part in parts] == [("a.py", 2), ("b.py", 1)]


def test_hide_keeps_the_word_out_of_code() -> None:
    text = "Uses `a b c d` here"
    for _ in range(20):
        hidden = hide(text, "walrus")
        assert "`a b c d`" in hidden
        assert hidden.replace(" walrus", "") == text


def test_add_review_posts_one_review_and_reads_back_its_comments(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[tuple[list[str], str | None]] = []

    def run(arguments: list[str], stdin: str | None = None, **_: object) -> str:
        calls.append((arguments, stdin))
        if "--paginate" in arguments:
            return json.dumps([{"id": 31, "body": "Why.", "path": "a.py", "line": 2}])
        return json.dumps({"id": 9})

    monkeypatch.setattr(github_module, "run", run)
    github = GitHub(UserAccount(IDENTITY))

    posted = github.add_review("acme/widgets", 7, "c0ffee", [("a.py", 2, "Why.")])

    (post, fields), (read, _) = calls
    assert "repos/acme/widgets/pulls/7/reviews" in post
    assert json.loads(fields or "") == {
        "commit_id": "c0ffee",
        "event": "COMMENT",
        "comments": [{"path": "a.py", "line": 2, "side": "RIGHT", "body": "Why."}],
    }
    assert "repos/acme/widgets/pulls/7/reviews/9/comments?per_page=100" in read
    assert [(comment.id, comment.kind) for comment in posted] == [
        (31, "review_comment")
    ]
