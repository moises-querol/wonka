from __future__ import annotations

from pathlib import Path

import pytest
from helpers import (
    FakeAgentRuns,
    FakeGitHub,
    configure,
    publish_first,
    read_log,
    verdict,
    writes,
)

from wonka import cli
from wonka.bot import REPLY_MARKER
from wonka.git import Comment, GitError, ReviewThread

PERSON = Comment(
    1, "review_comment", "maintainer", "OWNER", "Rename it.", "t", "app.py", 1
)
BOT = Comment(
    2,
    "review_comment",
    "rabbit[bot]",
    "MEMBER",
    "Add a test.",
    "t",
    "app.py",
    2,
    bot=True,
)
CONVERSATION = Comment(3, "conversation", "maintainer", "OWNER", "Update docs.", "t")
SUMMARY = Comment(4, "review", "maintainer", "OWNER", "Mind the README.", "t")
THREADS = [
    ReviewThread("T1", resolved=False, bot=False, comments=frozenset({1})),
    ReviewThread("T2", resolved=False, bot=True, comments=frozenset({2})),
]


def _signed(text: str) -> str:
    return f"{text}\n\n— wonka[bot]\n\n{REPLY_MARKER}"


@pytest.fixture
def published(plan: Path, agent_runs: FakeAgentRuns, github: FakeGitHub) -> Path:
    publish_first(plan, agent_runs)
    github.threads = list(THREADS)
    agent_runs.script = [writes("feature.py", "RENAMED = 1\n"), verdict()]
    return plan


def test_file_comments_are_answered_in_their_threads_and_the_rest_once(
    published: Path, agent_runs: FakeAgentRuns, github: FakeGitHub
) -> None:
    github.comments = [PERSON, BOT, CONVERSATION, SUMMARY]
    agent_runs.model.answers["reply.md"] = (
        "1: changed\nRenamed it.\n\n2: declined\nThe tests cover it.\n\n"
        "3: changed\nUpdated the guide.\n\n4: changed\nFixed the README."
    )

    assert cli.main(["apply", str(published)]) == 0

    assert github.thread_replies == [
        (7, 1, _signed("Renamed it.")),
        (7, 2, _signed("The tests cover it.")),
    ]
    assert github.replies == [(7, _signed("Updated the guide.\n\nFixed the README."))]
    _, request = agent_runs.model.calls[-2]
    assert '<comment number="1" author="maintainer">\nRename it.\n</comment>' in (
        request
    )


def test_a_reply_formatted_with_bullets_is_posted_whole(
    published: Path, agent_runs: FakeAgentRuns, github: FakeGitHub
) -> None:
    github.comments = [PERSON]
    formatted = "**Done.**\n- Renamed `old` in `app.py`.\n- Updated `docs/GUIDE.md`."
    agent_runs.model.answers["reply.md"] = f"1: changed\n{formatted}"

    assert cli.main(["apply", str(published)]) == 0

    assert github.thread_replies == [(7, 1, _signed(formatted))]


def test_no_conversation_reply_when_every_comment_was_on_a_file(
    published: Path, github: FakeGitHub
) -> None:
    github.comments = [PERSON]

    assert cli.main(["apply", str(published)]) == 0

    assert len(github.thread_replies) == 1
    assert github.replies == []


def test_a_reply_in_a_thread_answers_the_thread_and_wonkas_own_is_not_read(
    published: Path, agent_runs: FakeAgentRuns, github: FakeGitHub
) -> None:
    github.comments = [
        Comment(
            5,
            "review_comment",
            "wonka[bot]",
            "OWNER",
            _signed("Done."),
            "t",
            "app.py",
            1,
            in_reply_to=1,
        ),
        Comment(
            6,
            "review_comment",
            "maintainer",
            "OWNER",
            "Not quite.",
            "t",
            "app.py",
            1,
            in_reply_to=1,
        ),
    ]

    assert cli.main(["apply", str(published)]) == 0

    assert "Not quite." in agent_runs.requests[0]
    assert "Done." not in agent_runs.requests[0]
    assert [(number, comment) for number, comment, _ in github.thread_replies] == [
        (7, 1)
    ]


@pytest.mark.parametrize(
    ("policy", "resolved"),
    [(None, ["T2"]), ("bots", ["T2"]), ("always", ["T1", "T2"]), ("never", [])],
)
def test_threads_changed_for_are_resolved_as_the_setting_allows(
    published: Path,
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
    policy: str | None,
    resolved: list[str],
) -> None:
    if policy:
        configure(f'[github]\nresolve_threads = "{policy}"\n')
    github.comments = [PERSON, BOT]
    agent_runs.model.answers["reply.md"] = "1: changed\nDone.\n2: changed\nDone."

    assert cli.main(["apply", str(published)]) == 0

    assert github.resolved == resolved


def test_declined_and_resolved_threads_are_left_alone(
    published: Path, agent_runs: FakeAgentRuns, github: FakeGitHub
) -> None:
    configure('[github]\nresolve_threads = "always"\n')
    github.threads = [
        ReviewThread("T1", resolved=True, bot=False, comments=frozenset({1})),
        THREADS[1],
    ]
    github.comments = [PERSON, BOT]
    agent_runs.model.answers["reply.md"] = "1: changed\nDone.\n2: declined\nNo."

    assert cli.main(["apply", str(published)]) == 0

    assert github.resolved == []


def test_a_comment_the_answer_leaves_out_is_declined_with_a_plain_reply(
    published: Path, agent_runs: FakeAgentRuns, github: FakeGitHub
) -> None:
    github.comments = [BOT]
    agent_runs.model.answers["reply.md"] = "I renamed everything."

    assert cli.main(["apply", str(published)]) == 0

    assert github.resolved == []
    assert "see the pull request's changes" in github.thread_replies[0][2]


@pytest.mark.parametrize("failure", ["thread_reply", "threads", "resolve", "comment"])
def test_a_failed_reply_or_resolution_is_printed_and_the_run_succeeds(
    published: Path,
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
    failure: str,
    capsys: pytest.CaptureFixture[str],
) -> None:
    github.comments = [BOT, CONVERSATION]
    github.write_failures[failure] = GitError("gh failed: HTTP 403")
    agent_runs.model.answers["reply.md"] = "1: changed\nDone.\n2: changed\nDone."

    assert cli.main(["apply", str(published)]) == 0

    assert "Could not" in capsys.readouterr().err
    log = read_log(published)
    assert [entry["id"] for entry in log["addressed_comments"]] == [2, 3]
    assert log["runs"][-1]["outcome"] == "published"
