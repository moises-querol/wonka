from __future__ import annotations

from pathlib import Path
from subprocess import CompletedProcess

import pytest
from fake_github import FakeGitHub, notices
from helpers import (
    PULL_REQUEST_URL,
    FakeAgentRuns,
    Step,
    StoredPlan,
    configure,
    failed,
    git,
    read_log,
    verdict,
    writes,
)
from langchain_core.tools import BaseTool

from wonka import cli
from wonka.bot import REPLY_MARKER
from wonka.git import Comment, IssueReference, LabelledIssue

ISSUE = IssueReference("acme", "widgets", 42)
PLAN = (
    "# Plan\n\n## Steps\n1. Add it.\n\n## Acceptance criteria\n\n- The feature works\n"
)
SMALLER = PLAN.replace("# Plan", "# Smaller plan")
EDITED_AT = "2000-01-02T00:00:00Z"
EDITED_AGAIN_AT = "2000-01-03T00:00:00Z"


@pytest.fixture
def labelled(
    planned_issue: str,
    github: FakeGitHub,
    agent_runs: FakeAgentRuns,
    suite_results: list[CompletedProcess[str]],
    tmp_path: Path,
) -> StoredPlan:
    """Issue 42 carries the label; its first `work` plans `PLAN` and implements
    it. Return its stored plan."""
    github.labelled = [LabelledIssue(ISSUE)]
    github.issue_labels[42] = {"wonka"}
    agent_runs.script = [lambda tools: PLAN]
    implements(agent_runs)
    return StoredPlan(tmp_path / "workspace" / "acme" / "widgets" / "42")


def command(
    identifier: int,
    body: str,
    association: str = "OWNER",
    kind: str = "conversation",
    author: str = "maintainer",
    updated_at: str = "2000-01-01T00:00:00Z",
) -> Comment:
    return Comment(identifier, kind, author, association, body, updated_at)


def implements(agent_runs: FakeAgentRuns, name: str = "feature.py") -> None:
    agent_runs.script += [writes(name), verdict(), lambda tools: "Clean."]


def work() -> int:
    return cli.main(["work", "acme/widgets"])


def test_a_new_plan_is_implemented_in_the_same_run(
    labelled: StoredPlan, github: FakeGitHub
) -> None:
    assert work() == 0

    assert len(github.created) == 1
    log = read_log(labelled)
    status = github.status()
    assert github.posted[log["status_comment_id"]][0] == 42
    assert status.startswith("<!-- wonka:status -->\n\n### Wonka: `pr_open`")
    assert f"**Pull request:** {PULL_REQUEST_URL}" in status
    assert "# Plan" not in status
    assert "The feature works" not in status
    assert status.endswith(REPLY_MARKER)
    assert notices(github) == []
    assert github.added_labels == [(42, "wk-planned")]

    assert work() == 0

    assert len(github.posted) == 1
    assert [identifier for identifier, _ in github.edits] == [log["status_comment_id"]]


def test_planning_again_takes_the_guidance_and_implements_the_new_plan(
    labelled: StoredPlan, agent_runs: FakeAgentRuns, github: FakeGitHub
) -> None:
    work()
    github.on_issue = [command(102, "/wonka plan Use the cache.\nAnd keep it small.")]
    agent_runs.forget()
    new_plan = PLAN.replace("# Plan", "# New plan")
    agent_runs.script = [lambda tools: new_plan]
    implements(agent_runs, "cache.py")

    assert work() == 0

    request = agent_runs.requests[0]
    assert (
        "Guidance for this plan, from a person trusted to command Wonka:\n"
        '<comment author="maintainer">\nUse the cache.\nAnd keep it small.\n'
        "</comment>"
    ) in request
    assert "/wonka" not in request
    assert labelled.read_text(encoding="utf-8") == new_plan
    log = read_log(labelled)
    assert [entry["command"] for entry in log["commands"]] == ["plan"]
    assert log["runs"][-1]["trigger"] == "plan_updated"
    assert log["runs"][-1]["outcome"] == "published"


def cancels_while_working(github: FakeGitHub, association: str = "OWNER") -> Step:
    """Write the round's file, then have a person cancel while the run works."""

    def step(tools: dict[str, BaseTool]) -> str:
        writes("feature.py")(tools)
        github.on_issue.append(command(102, "/wonka cancel", association))
        return "Changed files."

    return step


@pytest.mark.parametrize("met", [False, True])
def test_cancel_ends_a_running_step_and_holds_the_issue_until_apply(
    labelled: StoredPlan,
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
    capsys: pytest.CaptureFixture[str],
    met: bool,
) -> None:
    configure("[github]\n")
    agent_runs.script = [
        lambda tools: PLAN,
        cancels_while_working(github),
        verdict(met=met),
    ]

    assert work() == 0

    assert github.created == []
    assert len(agent_runs.requests) == 3
    log = read_log(labelled)
    assert log["runs"][-1]["outcome"] == "cancelled"
    assert log["cancelled"] is True
    assert (
        git(labelled.parent / "repo", "rev-list", "--count", "origin/main..HEAD") == "0"
    )
    assert [(e["id"], e["outcome"]) for e in log["commands"]] == [(102, "done")]
    assert "### Wonka: Cancelled by `/wonka cancel`" in github.status()
    assert "nothing more was committed or pushed" in capsys.readouterr().out

    agent_runs.forget()
    assert work() == 0

    assert agent_runs.requests == []
    assert "Cancelled by `/wonka cancel`;" in capsys.readouterr().out
    github.on_issue.append(command(103, "/wonka apply"))
    # Files the cancelled run's review passed keep its verdicts.
    agent_runs.script += (
        [writes("feature.py"), lambda tools: "Clean."]
        if met
        else [writes("feature.py"), verdict(), lambda tools: "Clean."]
    )

    assert work() == 0

    assert len(github.created) == 1
    log = read_log(labelled)
    assert (log["cancelled"], log["runs"][-1]["outcome"]) == (False, "published")


@pytest.mark.parametrize("association", ["CONTRIBUTOR", "NONE"])
def test_a_running_step_ignores_a_cancel_from_an_untrusted_role(
    labelled: StoredPlan,
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
    association: str,
) -> None:
    configure("[github]\n")
    agent_runs.script = [
        lambda tools: PLAN,
        cancels_while_working(github, association),
        verdict(),
        lambda tools: "Clean.",
    ]

    assert work() == 0

    assert len(github.created) == 1
    assert "cancelled" not in read_log(labelled)


def test_cancel_between_steps_holds_the_issue_until_it_is_planned_again(
    labelled: StoredPlan,
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
    capsys: pytest.CaptureFixture[str],
) -> None:
    work()
    github.on_issue = [command(102, "/wonka cancel")]
    agent_runs.forget()
    capsys.readouterr()

    assert work() == 0

    assert agent_runs.requests == []
    assert read_log(labelled)["cancelled"] is True
    assert "Cancelled by `/wonka cancel`;" in capsys.readouterr().out
    github.on_issue.append(command(103, "/wonka plan Keep it small."))
    agent_runs.script = [lambda tools: PLAN.replace("# Plan", "# Small plan")]
    implements(agent_runs, "small.py")

    assert work() == 0

    log = read_log(labelled)
    assert log["cancelled"] is False
    assert log["runs"][-1]["outcome"] == "published"


def test_apply_retries_the_same_plan_instead_of_planning_again(
    labelled: StoredPlan,
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
    suite_results: list[CompletedProcess[str]],
) -> None:
    configure("[apply]\nmax_rounds = 1\n")
    agent_runs.script = [lambda tools: PLAN, writes("feature.py")]
    suite_results.append(failed("FAILED test_feature - still broken"))

    assert work() == 1

    status = github.status()
    assert "### Wonka: The last run did not finish" in status
    assert "**Why it stopped:**" in status
    assert "still broken" in status
    assert notices(github) == []
    github.on_issue = [command(101, "/wonka apply")]
    agent_runs.forget()
    implements(agent_runs)

    assert work() == 0

    assert "Guidance" not in agent_runs.requests[0]
    assert not agent_runs.requests[0].startswith("Issue: ")
    assert labelled.read_text(encoding="utf-8") == PLAN
    assert len(github.created) == 1
    assert read_log(labelled)["runs"][-1]["outcome"] == "published"


def test_apply_refuses_a_plan_that_leaves_everything_to_a_person(
    labelled: StoredPlan,
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
) -> None:
    tasks = "- Run `uv add httpx`."
    agent_runs.script = [lambda tools: f"## For a person\n{tasks}\n"]

    assert work() == 0

    github.on_issue = [command(101, "/wonka apply")]

    assert work() == 0

    log = read_log(labelled)
    assert [(entry["id"], entry["outcome"]) for entry in log["commands"]] == [
        (101, "refused")
    ]
    assert github.created == []
    (reply,) = [body for body in notices(github) if "a person, so there" in body]
    assert tasks in reply


def test_apply_refuses_a_plan_that_finds_the_issue_already_done(
    labelled: StoredPlan,
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
) -> None:
    agent_runs.script = [lambda tools: "## Already done\n- `merge.py`.\n"]

    assert work() == 0

    github.labelled.extend(github.closed_labelled)
    github.on_issue = [command(101, "/wonka apply")]

    assert work() == 0

    log = read_log(labelled)
    assert [(entry["id"], entry["outcome"]) for entry in log["commands"]] == [
        (101, "refused")
    ]
    assert github.created == []
    assert any("already done, so there" in body for body in notices(github))


def test_apply_goes_on_with_an_open_pull_request_under_a_plan_without_steps(
    labelled: StoredPlan,
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
) -> None:
    work()
    github.on_issue = [command(101, "/wonka plan Leave the rest to me.")]
    agent_runs.forget()
    agent_runs.script = [lambda tools: "## For a person\n- Deploy it.\n"]
    work()
    github.on_issue.append(command(102, "/wonka apply"))
    implements(agent_runs, "deploy.py")

    assert work() == 0

    log = read_log(labelled)
    assert [(entry["id"], entry["outcome"]) for entry in log["commands"]] == [
        (101, "done"),
        (102, "done"),
    ]
    assert log["runs"][-1]["trigger"] == "resume"
    assert log["pull_request"]["number"] == 7
    assert len(github.created) == 1


def test_apply_refuses_a_split_plan(
    labelled: StoredPlan,
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
) -> None:
    agent_runs.script = [
        lambda tools: (
            "## Split\n### Add the parser\nRepository: acme/widgets\n"
            "Acceptance criteria:\n- It parses.\n"
        ),
        # The sub-issue filed for the piece is planned at the next call.
        lambda tools: "## Refused\nNot now.\n",
    ]

    assert work() == 0

    assert github.created == []
    github.on_issue = [command(101, "/wonka apply")]

    assert work() == 0

    log = read_log(labelled)
    assert [(entry["id"], entry["outcome"]) for entry in log["commands"]] == [
        (101, "refused")
    ]
    assert "retry_after_run" not in log
    assert github.created == []
    (reply,) = [body for body in notices(github) if "nothing to implement" in body]
    assert "### Add the parser (acme/widgets#100)" in reply
    assert "files each as a sub-issue" in reply


@pytest.mark.parametrize(
    ("body", "outcome", "reply"),
    [
        ("/wonka help", "done", "| `/wonka apply` |"),
        ("/wonka frobnicate", "refused", "Unknown command `/wonka frobnicate`."),
    ],
)
def test_help_and_unknown_commands_reply_with_the_commands(
    labelled: StoredPlan,
    github: FakeGitHub,
    body: str,
    outcome: str,
    reply: str,
) -> None:
    github.on_issue = [command(101, body)]

    assert work() == 0

    (entry,) = read_log(labelled)["commands"]
    assert (entry["id"], entry["outcome"]) == (101, outcome)
    (answer,) = [text for text in notices(github) if "| Command | Effect |" in text]
    assert reply in answer
    assert answer.endswith(REPLY_MARKER)


def test_only_people_with_a_trusted_role_command_and_each_command_counts_once(
    labelled: StoredPlan, github: FakeGitHub
) -> None:
    configure('[github]\ntrusted_logins = ["rabbit[bot]"]\n')
    github.on_issue = [
        command(101, "/wonka apply", "CONTRIBUTOR"),
        command(102, "/wonka apply", "NONE", author="rabbit[bot]"),
        command(103, f"/wonka apply\n{REPLY_MARKER}"),
        command(104, "/wonka help", "MEMBER"),
    ]

    work()
    work()

    assert [entry["id"] for entry in read_log(labelled)["commands"]] == [104]


@pytest.fixture
def in_review(
    labelled: StoredPlan, agent_runs: FakeAgentRuns, github: FakeGitHub
) -> StoredPlan:
    """Issue 42 is implemented and its pull request open."""
    work()
    agent_runs.forget()
    return labelled


def test_commands_in_the_pull_requests_conversation_count_too(
    in_review: StoredPlan, github: FakeGitHub
) -> None:
    github.on_pull_request = [command(201, "/wonka help")]

    assert work() == 0

    entry = read_log(in_review)["commands"][-1]
    assert (entry["id"], entry["outcome"]) == (201, "done")


def test_a_command_on_a_file_or_in_a_review_gets_one_pointer_to_the_conversation(
    in_review: StoredPlan, agent_runs: FakeAgentRuns, github: FakeGitHub
) -> None:
    github.on_pull_request = [
        command(5, "/wonka apply", kind="review_comment"),
        command(6, "/wonka apply", kind="review"),
    ]

    work()
    work()

    pointers = [
        (number, body)
        for number, body in github.posted.values()
        if "Commands go in the pull request's conversation" in body
    ]
    assert [number for number, _ in pointers] == [7, 7]
    log = read_log(in_review)
    assert [(entry["kind"], entry["outcome"]) for entry in log["commands"]] == [
        ("review_comment", "refused"),
        ("review", "refused"),
    ]
    assert agent_runs.model.calls[-1][0] != "triage.md"


def place_command(github: FakeGitHub, place: str, comment: Comment) -> int:
    """Put a comment on the issue or its pull request; return where it is."""
    if place == "issue":
        github.on_issue = [comment]
        return 42
    github.on_pull_request = [comment]
    return 7


def edit_replies(github: FakeGitHub) -> list[tuple[int, str]]:
    return [
        (number, body)
        for number, body in github.posted.values()
        if "ignores edits to a command" in body
    ]


@pytest.mark.parametrize("place", ["issue", "pull_request"])
@pytest.mark.parametrize(
    ("body", "outcome"), [("/wonka help", "done"), ("/wonka unknown", "refused")]
)
def test_an_edit_to_a_command_that_ran_is_ignored_and_answered_once(
    in_review: StoredPlan,
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
    place: str,
    body: str,
    outcome: str,
) -> None:
    number = place_command(github, place, command(301, body))
    work()
    agent_runs.forget()

    place_command(
        github,
        place,
        command(301, "/wonka plan write a new parser", updated_at=EDITED_AT),
    )
    assert work() == 0

    ((posted_on, reply),) = edit_replies(github)
    assert posted_on == number
    assert f"`{body}`" in reply
    assert "new comment" in reply
    assert reply.endswith(REPLY_MARKER)
    assert agent_runs.requests == []
    log = read_log(in_review)
    assert [(entry["id"], entry["outcome"]) for entry in log["commands"]] == [
        (301, outcome)
    ]

    place_command(
        github,
        place,
        command(301, "/wonka plan write two parsers", updated_at=EDITED_AGAIN_AT),
    )
    assert work() == 0

    assert len(edit_replies(github)) == 1
    assert agent_runs.requests == []


@pytest.mark.parametrize("place", ["issue", "pull_request"])
def test_a_command_edited_before_it_is_handled_is_read_as_it_stands(
    in_review: StoredPlan, github: FakeGitHub, place: str
) -> None:
    place_command(github, place, command(301, "/wonka help", updated_at=EDITED_AT))

    assert work() == 0
    assert work() == 0

    assert edit_replies(github) == []
    assert any("| Command | Effect |" in text for text in notices(github))
    entry = read_log(in_review)["commands"][-1]
    assert (entry["id"], entry["outcome"]) == (301, "done")


def supersede_with(
    agent_runs: FakeAgentRuns, github: FakeGitHub, plan: str = SMALLER
) -> None:
    """Comment `/wonka plan` on the open pull request 7, planning `plan`."""
    github.on_pull_request = [command(201, "/wonka plan Do it another way.")]
    agent_runs.script = [lambda tools: plan]


def breaks(tools: dict[str, BaseTool]) -> str:
    raise ValueError("The implementation broke.")


def test_a_refused_plan_keeps_the_pull_request_and_says_so_there(
    in_review: StoredPlan, agent_runs: FakeAgentRuns, github: FakeGitHub
) -> None:
    supersede_with(agent_runs, github, "## Refused\nIt asks for secrets.\n")

    assert work() == 0
    assert work() == 0

    log = read_log(in_review)
    assert log["pull_request"]["number"] == 7
    assert "superseded_work" not in log
    assert github.closed == []
    (notice,) = [
        body
        for number, body in github.posted.values()
        if number == 7 and "`/wonka plan <guidance>`" in body
    ]
    assert "opened no pull request" not in notice


def test_a_new_plan_that_publishes_nothing_says_so_on_the_superseded_one(
    in_review: StoredPlan, agent_runs: FakeAgentRuns, github: FakeGitHub
) -> None:
    supersede_with(agent_runs, github)
    agent_runs.script.append(breaks)

    assert work() == 1

    log = read_log(in_review)
    assert log["superseded_work"]["pull_request"]["number"] == 7
    assert github.closed == []
    (notice,) = [
        body
        for number, body in github.posted.values()
        if number == 7 and "opened no pull request" in body
    ]
    assert ISSUE.url in notice
    assert "The implementation broke." in notice


def test_commands_on_a_superseded_pull_request_are_still_read(
    in_review: StoredPlan, agent_runs: FakeAgentRuns, github: FakeGitHub
) -> None:
    supersede_with(agent_runs, github)
    agent_runs.script.append(breaks)
    work()
    github.on_issue = [command(203, "/wonka help")]
    github.on_pull_request.append(command(202, "/wonka cancel"))

    assert work() == 0

    log = read_log(in_review)
    assert [(entry["id"], entry["outcome"]) for entry in log["commands"]] == [
        (201, "done"),
        (202, "done"),
        (203, "done"),
    ]
    assert log["cancelled"] is True

    assert work() == 0

    assert len(read_log(in_review)["commands"]) == 3


@pytest.mark.parametrize("state", ["merged", "closed"])
def test_a_superseded_pull_request_merged_or_closed_is_no_longer_read(
    in_review: StoredPlan, agent_runs: FakeAgentRuns, github: FakeGitHub, state: str
) -> None:
    supersede_with(agent_runs, github)
    agent_runs.script.append(breaks)
    work()
    github.pull_request_states[7] = state
    github.on_pull_request.append(command(202, "/wonka cancel"))

    work()

    log = read_log(in_review)
    assert "superseded_work" not in log
    assert [entry["id"] for entry in log["commands"]] == [201]


def test_commands_never_reach_triage_from_apply(
    in_review: StoredPlan, agent_runs: FakeAgentRuns, github: FakeGitHub
) -> None:
    github.comments = [
        command(301, "/wonka help"),
        command(7, "/wonka apply", kind="review_comment"),
    ]
    calls = len(agent_runs.model.calls)

    assert cli.main(["apply", str(in_review)]) == 0

    assert agent_runs.model.calls[calls:] == []
    log = read_log(in_review)
    assert log["addressed_comments"] == []
    assert not log.get("commands")


def test_cancel_on_a_pull_request_records_the_hold_and_can_resume(
    in_review: StoredPlan, agent_runs: FakeAgentRuns, github: FakeGitHub
) -> None:
    in_review.write_text(PLAN + "\n", encoding="utf-8")
    github.on_issue.append(command(102, "/wonka apply"))

    def cancel(tools: dict[str, BaseTool]) -> str:
        writes("another.py")(tools)
        github.on_pull_request.append(command(201, "/wonka cancel"))
        return "Changed files."

    agent_runs.script = [cancel, verdict(met=False)]
    assert work() == 0
    log = read_log(in_review)
    assert log["runs"][-1]["outcome"] == "cancelled"
    assert log["cancelled"] is True
    assert log["commands"][-1] == {
        "kind": "conversation",
        "id": 201,
        "command": "cancel",
        "outcome": "done",
        "updated_at": "2000-01-01T00:00:00Z",
    }
    agent_runs.forget()
    assert work() == 0
    assert agent_runs.requests == []
    github.on_pull_request.append(command(202, "/wonka apply"))
    agent_runs.script = [writes("another.py"), verdict()]
    assert work() == 0
    assert read_log(in_review)["cancelled"] is False
    assert read_log(in_review)["runs"][-1]["outcome"] == "published"


def test_apply_lifts_a_cancel_before_the_first_plan(
    labelled: StoredPlan, github: FakeGitHub
) -> None:
    github.on_issue = [command(101, "/wonka cancel")]
    assert work() == 0
    assert not labelled.exists()
    github.on_issue.append(command(102, "/wonka apply"))
    assert work() == 0
    log = read_log(labelled)
    assert log["cancelled"] is False
    assert log["runs"][-1]["outcome"] == "published"


def test_cancel_during_refactor_does_not_commit_or_push_the_refactor(
    labelled: StoredPlan, agent_runs: FakeAgentRuns, github: FakeGitHub
) -> None:
    configure("[github]\n")

    def cancel(tools: dict[str, BaseTool]) -> str:
        writes("cleanup.py")(tools)
        github.on_issue.append(command(102, "/wonka cancel"))
        return "Cleaned up."

    agent_runs.script = [
        lambda tools: PLAN,
        writes("feature.py"),
        verdict(),
        cancel,
        verdict(),
    ]
    assert work() == 0
    log = read_log(labelled)
    assert log["runs"][-1]["outcome"] == "cancelled"
    assert log["cancelled"] is True
    assert github.created == []
    assert (
        git(labelled.parent / "repo", "rev-list", "--count", "origin/main..HEAD") == "1"
    )
    assert (labelled.parent / "repo" / "cleanup.py").exists()


def test_the_status_comment_lists_the_issues_opened_for_later(
    labelled: StoredPlan, agent_runs: FakeAgentRuns, github: FakeGitHub
) -> None:
    body = "## Question\n\nShould it expire?\n\n## Context\n\nIt grows.\n\n## Notes\n"

    def asks(tools: dict[str, BaseTool]) -> str:
        tools["open_issue"].invoke(
            {"kind": "question", "title": "question: expire it?", "body": body}
        )
        writes("feature.py")(tools)
        return "Changed files."

    agent_runs.script = [lambda tools: PLAN, asks, verdict(), lambda tools: "Clean."]

    assert work() == 0

    (opened,) = github.created_issues
    assert (
        "**Issues opened for later:**\n\n"
        f"- question: expire it? (question): {opened['reference'].url}"
    ) in github.status()
