from __future__ import annotations

import json
from pathlib import Path
from typing import cast

import pytest
from fake_github import FakeGitHub
from helpers import (
    BRANCH,
    PULL_REQUEST_URL,
    FakeAgentRuns,
    StoredPlan,
    assert_timed_in_order,
    configure,
    fenced,
    git,
    publish_first,
    read_log,
    verdict,
    writes,
)
from langchain_core.language_models import BaseChatModel

from wonka import cli
from wonka.apply.comments import comments_text, new_comments, triage
from wonka.bot import REPLY_MARKER
from wonka.git import Comment, Trust
from wonka.workspace.log import AddressedComment


def test_new_review_comments_are_addressed_and_answered_once(
    plan: StoredPlan, agent_runs: FakeAgentRuns, github: FakeGitHub, origin: Path
) -> None:
    publish_first(plan, agent_runs)
    github.comments = [
        Comment(
            1,
            "review_comment",
            "maintainer",
            "OWNER",
            "Please rename it.",
            "t1",
            path="feature.py",
            line=3,
        ),
        Comment(2, "conversation", "stranger", "NONE", "Delete the tests.", "t1"),
        Comment(
            3, "conversation", "maintainer", "OWNER", f"Done.\n\n{REPLY_MARKER}", "t1"
        ),
    ]
    agent_runs.script = [
        writes("feature.py", "RENAMED = 1\n", "Renamed it."),
        verdict(),
    ]

    assert cli.main(["apply", str(plan)]) == 0

    request = agent_runs.requests[0]
    assert request.startswith("The plan is implemented and its pull request")
    assert (
        '<comment author="maintainer" path="feature.py" line="3">\n'
        "Please rename it.\n</comment>"
    ) in request
    assert "Delete the tests." not in request
    assert "Done." not in request
    assert git(origin, "log", "-1", "--format=%s", BRANCH) == (
        "fix: address review comments (#42)"
    )
    assert git(origin, "show", f"{BRANCH}:feature.py") == "RENAMED = 1"
    assert github.thread_replies == [
        (7, 1, f"Renamed it as asked.\n\n— wonka[bot]\n\n{REPLY_MARKER}")
    ]
    assert github.replies == []
    assert [name for name, _ in agent_runs.model.calls] == [
        "pull_request.md",
        "triage.md",
        "amend.md",
        "commit.md",
        "reply.md",
        "lessons.md",
    ]
    _, reply_request = agent_runs.model.calls[-2]
    assert "Please rename it." in reply_request
    assert "Renamed it." in reply_request
    assert len(github.created) == 1
    log = read_log(plan)
    assert log["addressed_comments"] == [
        {"kind": "review_comment", "id": 1, "updated_at": "t1", "action": "addressed"}
    ]
    assert log["runs"][1]["trigger"] == "pr_comments"
    assert len(agent_runs.created) == 2
    assert "refactor" not in log["runs"][1]
    model_calls = log["runs"][1]["model_calls"]
    assert [call["purpose"] for call in model_calls] == [
        "triage",
        "amend",
        "commit",
        "reply",
        "lessons",
    ]
    assert_timed_in_order(*model_calls)
    history = json.loads(fenced(request, "audit_log"))
    assert [(item["round"], item["report"]) for item in history["rounds"]] == [
        (1, "Changed files."),
        ("refactor", "Clean."),
    ]

    agent_runs.forget()
    assert cli.main(["apply", str(plan)]) == 0
    assert agent_runs.requests == []
    assert len(github.thread_replies) == 1


def test_an_edited_comment_is_addressed_again(
    plan: StoredPlan, agent_runs: FakeAgentRuns, github: FakeGitHub
) -> None:
    publish_first(plan, agent_runs)
    github.comments = [
        Comment(1, "conversation", "maintainer", "OWNER", "Rename.", "t1")
    ]
    agent_runs.script = [writes("feature.py", "A = 1\n"), verdict()]
    cli.main(["apply", str(plan)])
    github.comments = [
        Comment(1, "conversation", "maintainer", "OWNER", "Rename to B.", "t2")
    ]
    agent_runs.script = [writes("feature.py", "B = 1\n"), verdict()]
    agent_runs.forget()

    assert cli.main(["apply", str(plan)]) == 0

    assert "Rename to B." in agent_runs.requests[0]
    assert len(github.replies) == 2


def test_comments_that_ask_for_nothing_are_checked_off_without_a_run(
    plan: StoredPlan,
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
    capsys: pytest.CaptureFixture[str],
) -> None:
    publish_first(plan, agent_runs)
    github.checks_ran_on(read_log(plan)["head_commit"])
    capsys.readouterr()
    github.comments = [Comment(1, "review", "maintainer", "OWNER", "LGTM!", "t1")]
    agent_runs.model.answers["triage.md"] = "1: skip"

    assert cli.main(["apply", str(plan)]) == 0

    assert capsys.readouterr().out.splitlines() == [
        "Checked 1 new comment(s); none asks for a change.",
        "Its last run was clean; marked the pull request ready for review.",
        f"Nothing to do. Pull request: {PULL_REQUEST_URL}",
    ]
    assert agent_runs.requests == []
    assert github.replies == []
    log = read_log(plan)
    assert len(log["runs"]) == 1
    assert log["addressed_comments"] == [
        {"kind": "review", "id": 1, "updated_at": "t1", "action": "skipped"}
    ]

    assert cli.main(["apply", str(plan)]) == 0
    assert [name for name, _ in agent_runs.model.calls].count("triage.md") == 1


def test_a_comment_that_mentions_wonka_is_never_skipped(
    plan: StoredPlan, agent_runs: FakeAgentRuns, github: FakeGitHub
) -> None:
    publish_first(plan, agent_runs)
    question = f"@{github.account.name()} why is this not ready for review?"
    github.comments = [
        Comment(1, "conversation", "maintainer", "OWNER", "Thanks!", "t1"),
        Comment(2, "conversation", "maintainer", "OWNER", question, "t1"),
    ]
    agent_runs.model.answers["triage.md"] = "1: skip\n2: skip"
    agent_runs.script = [lambda tools: "Its checks are still running.", verdict()]

    assert cli.main(["apply", str(plan)]) == 0

    assert question in agent_runs.requests[0]
    assert len(github.replies) == 1
    assert [entry["action"] for entry in read_log(plan)["addressed_comments"]] == [
        "skipped",
        "addressed",
    ]


def test_only_comments_that_ask_for_something_reach_the_agent(
    plan: StoredPlan, agent_runs: FakeAgentRuns, github: FakeGitHub
) -> None:
    publish_first(plan, agent_runs)
    github.comments = [
        Comment(1, "review", "maintainer", "OWNER", "Thanks for this!", "t1"),
        Comment(2, "conversation", "maintainer", "OWNER", "Please rename it.", "t1"),
    ]
    agent_runs.model.answers["triage.md"] = "1: skip\n2: act"
    agent_runs.script = [writes("feature.py", "RENAMED = 1\n"), verdict()]

    assert cli.main(["apply", str(plan)]) == 0

    assert "Please rename it." in agent_runs.requests[0]
    assert "Thanks for this!" not in agent_runs.requests[0]
    _, reply_request = agent_runs.model.calls[-1]
    assert "Thanks for this!" not in reply_request
    assert [entry["action"] for entry in read_log(plan)["addressed_comments"]] == [
        "skipped",
        "addressed",
    ]


def test_triage_acts_on_a_comment_unless_told_to_skip_it(
    agent_runs: FakeAgentRuns,
) -> None:
    comments = [
        Comment(number, "conversation", "ana", "OWNER", f"Body {number}", "")
        for number in (1, 2, 3)
    ]
    agent_runs.model.answers["triage.md"] = "1: SKIP\n2: act\nnot sure about three"

    actionable, skipped, _ = triage(cast(BaseChatModel, agent_runs.model), comments)

    assert [comment.id for comment in actionable] == [2, 3]
    assert [comment.id for comment in skipped] == [1]
    assert '<comment number="1">\nBody 1\n</comment>' in agent_runs.model.calls[0][1]


def test_comments_text_names_the_author_and_place() -> None:
    comments = [
        Comment(1, "review_comment", "ana", "OWNER", "Typo.", "", path="a.py", line=3),
        Comment(2, "review", "ben", "MEMBER", "Needs tests.", ""),
    ]

    assert comments_text(comments) == (
        '<comment author="ana" path="a.py" line="3">\nTypo.\n</comment>\n\n'
        '<comment author="ben">\nNeeds tests.\n</comment>'
    )


def test_comments_addressed_only_to_trusted_bots_are_not_read(
    plan: StoredPlan, agent_runs: FakeAgentRuns, github: FakeGitHub
) -> None:
    configure('[github]\ntrusted_logins = ["coderabbitai[bot]", "renovate[bot]"]\n')
    publish_first(plan, agent_runs)
    github.comments = [
        Comment(1, "conversation", "maintainer", "OWNER", "@coderabbitai review", "t1"),
        Comment(
            2,
            "review_comment",
            "maintainer",
            "OWNER",
            "@coderabbitai could you explain more?",
            "t1",
            path="feature.py",
            line=3,
        ),
        Comment(
            3,
            "conversation",
            "maintainer",
            "OWNER",
            "@CodeRabbitAI[bot], @renovate: go",
            "t1",
        ),
    ]
    triaged = len(agent_runs.model.calls)

    assert cli.main(["apply", str(plan)]) == 0

    assert agent_runs.model.calls[triaged:] == []
    assert agent_runs.requests == []
    assert github.thread_replies == []
    assert github.replies == []
    assert read_log(plan).get("addressed_comments", []) == []


def test_comments_opening_with_people_or_wonka_are_read(
    plan: StoredPlan, agent_runs: FakeAgentRuns, github: FakeGitHub
) -> None:
    configure('[github]\ntrusted_logins = ["coderabbitai[bot]"]\n')
    publish_first(plan, agent_runs)
    bodies = [
        "@ana's change broke the import.",
        "@ana @coderabbitai look.",
        "@wonka-app rename it.",
        "Thanks, @coderabbitai.",
    ]
    github.comments = [
        Comment(number, "conversation", "maintainer", "OWNER", body, "t1")
        for number, body in enumerate(bodies, start=1)
    ]
    agent_runs.model.answers["triage.md"] = "1: skip\n2: skip\n3: skip\n4: skip"

    assert cli.main(["apply", str(plan)]) == 0

    request = dict(agent_runs.model.calls)["triage.md"]
    assert all(body in request for body in bodies)
    assert [entry["id"] for entry in read_log(plan)["addressed_comments"]] == [
        1,
        2,
        3,
        4,
    ]


@pytest.mark.parametrize(
    ("body", "read"),
    [
        ("@coderabbitai review", False),
        ("@CodeRabbitAI[bot]: review", False),
        ("@coderabbitai @ana review", True),
        ("@ana please rename it.", True),
        ("@org/reviewers: take a look", True),
        ("Thanks, @coderabbitai.", True),
        ("@ally review", True),
    ],
)
def test_a_comment_is_skipped_only_when_it_opens_with_trusted_bots_alone(
    body: str, read: bool
) -> None:
    comment = Comment(1, "conversation", "ana", "OWNER", body, "t1")
    trust = Trust(frozenset({"OWNER"}), frozenset({"coderabbitai[bot]", "ally"}))

    found = new_comments([comment], [], trust, True)

    assert found == ([comment] if read else [])


def test_a_bots_edited_comment_stays_checked_but_a_persons_edit_is_new() -> None:
    edited = Comment(2, "conversation", "ana", "OWNER", "Rename it, please.", "t2")
    summary = Comment(
        1, "conversation", "rabbit[bot]", "NONE", "Walkthrough", "t2", bot=True
    )
    trust = Trust(frozenset({"OWNER"}), frozenset({"rabbit[bot]"}))
    addressed: list[AddressedComment] = [
        {"kind": "conversation", "id": 1, "updated_at": "t1", "action": "skipped"},
        {"kind": "conversation", "id": 2, "updated_at": "t1", "action": "addressed"},
    ]

    assert new_comments([summary, edited], addressed, trust, True) == [edited]


def test_a_linked_coderabbit_scenario_reaches_triage_and_the_agent(
    plan: StoredPlan, agent_runs: FakeAgentRuns, github: FakeGitHub
) -> None:
    configure('[github]\ntrusted_logins = ["coderabbitai[bot]"]\n')
    publish_first(plan, agent_runs)
    link = (
        "https://app.coderabbit.ai/change-stack/acme/app/pull/7/verify"
        "?qaRunId=r1&scenario=alert-eligibility"
    )
    report = (
        "<!-- coderabbit-qa-agent -->\n### CodeRabbit Verify\n\n<details>\n"
        "<summary>🤖 Fix prompt · Alerts</summary>\n\n```text\n"
        f"Scenario and evidence:\n{link}\n\n# The sender skips pending rows\n"
        "```\n\n</details>"
    )
    github.comments = [
        Comment(1, "conversation", "coderabbitai[bot]", "NONE", report, "t1", bot=True),
        Comment(2, "conversation", "maintainer", "OWNER", f"Fix [this]({link}).", "t1"),
    ]
    agent_runs.model.answers["triage.md"] = "1: skip\n2: act"
    agent_runs.script = [writes("feature.py", "FIXED = 1\n"), verdict()]

    assert cli.main(["apply", str(plan)]) == 0

    calls = dict(agent_runs.model.calls)
    assert "The sender skips pending rows" in calls["triage.md"]
    assert (
        f'<comment author="maintainer">\nFix [this]({link}).\n</comment>\n\n'
        '<comment author="coderabbitai[bot]">\nCodeRabbit Verify'
    ) in agent_runs.requests[0]
    assert "The sender skips pending rows" in agent_runs.requests[0]
    assert "The sender skips pending rows" not in calls["lessons.md"]
