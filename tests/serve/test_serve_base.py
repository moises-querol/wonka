from __future__ import annotations

import hashlib
import hmac
import json
from http import HTTPStatus

import pytest
from helpers import FakeAgentRuns, FakeGitHub, configure

from wonka.git import Check, GitError, IssueReference, PullRequest
from wonka.serve.command import Receiver, StepQueue
from wonka.serve.events import Router

SECRET = "hush"
SLUG = "acme/widgets"
BASE = "main"
COMMIT = "a" * 40
ANOTHER = "b" * 40
THIRD = "c" * 40
RUN_URL = "https://github.com/acme/widgets/actions/runs/1"
PULL_REQUEST_URL = "https://github.com/acme/widgets/pull/7"
MARKER = "wk-base-broken"
REPOSITORY = {"full_name": SLUG, "default_branch": BASE}


def _ignore(reference: IssueReference) -> None:
    """Stand in for the commands a base-branch delivery never queues."""


@pytest.fixture
def receiver(github: FakeGitHub) -> Receiver:
    router = Router(github, "wonka", "wonka/", BASE, lambda slug: [])  # type: ignore[arg-type]
    return Receiver(SECRET, router, StepQueue(_ignore, _ignore))


def signature(body: bytes, secret: str = SECRET) -> str:
    digest = hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    return f"sha256={digest}"


def deliver(
    receiver: Receiver,
    *,
    action: str = "completed",
    branch: str = BASE,
    payload_sha: str = COMMIT,
    event: str = "check_suite",
) -> HTTPStatus:
    """Deliver a check suite whose payload names some commit of the base branch."""
    body = json.dumps(
        {
            "repository": REPOSITORY,
            "action": action,
            "check_suite": {"head_branch": branch, "head_sha": payload_sha},
        }
    ).encode()
    return receiver.deliver(event, signature(body), body)


def deliver_status(
    receiver: Receiver, *, state: str = "success", branch: str = BASE
) -> HTTPStatus:
    """Deliver a commit status that names the branches the commit is on."""
    body = json.dumps(
        {
            "repository": REPOSITORY,
            "state": state,
            "sha": COMMIT,
            "branches": [{"name": branch}],
        }
    ).encode()
    return receiver.deliver("status", signature(body), body)


def failed(name: str = "lint") -> Check:
    return Check(1, name, "completed", "failure", html_url=RUN_URL)


def passed(name: str = "tests") -> Check:
    return Check(2, name, "completed", "success")


def running(name: str = "build") -> Check:
    return Check(3, name, "in_progress", None)


def failed_status(name: str = "ci/external") -> Check:
    return Check(
        9, name, "completed", "failure", summary="Build failed", html_url=RUN_URL
    )


def pending_status(name: str = "ci/external") -> Check:
    return Check(10, name, "in_progress", None)


def test_a_failed_base_check_opens_one_marker_issue(
    receiver: Receiver,
    github: FakeGitHub,
    agent_runs: FakeAgentRuns,
    capsys: pytest.CaptureFixture[str],
) -> None:
    github.latest_commit_sha = COMMIT
    github.checks_by_commit[COMMIT] = [failed()]
    github.pull_requests_by_commit[COMMIT] = [PullRequest(7, PULL_REQUEST_URL)]

    assert deliver(receiver) == HTTPStatus.ACCEPTED

    (created,) = github.created_issues
    body = created["body"]
    assert created["slug"] == SLUG
    assert COMMIT in body
    assert "`lint`" in body
    assert RUN_URL in body
    assert PULL_REQUEST_URL in body
    assert github.added_labels == [(created["reference"].number, MARKER)]
    assert MARKER not in ("", "wonka")
    assert github.latest_commits == [(SLUG, BASE)]
    assert agent_runs.requests == []
    assert agent_runs.model.calls == []
    assert receiver.queue.waiting == []
    assert "check_suite: " in capsys.readouterr().err


def test_the_latest_commit_decides_whatever_the_payload_names(
    receiver: Receiver, github: FakeGitHub
) -> None:
    github.latest_commit_sha = COMMIT
    github.checks_by_commit[COMMIT] = [failed()]

    assert deliver(receiver, payload_sha=ANOTHER) == HTTPStatus.ACCEPTED

    assert len(github.created_issues) == 1


@pytest.mark.parametrize("checks", [[running()], [running(), passed()]])
def test_a_base_branch_whose_checks_only_run_opens_nothing(
    receiver: Receiver, github: FakeGitHub, checks: list[Check]
) -> None:
    github.latest_commit_sha = COMMIT
    github.checks_by_commit[COMMIT] = checks

    assert deliver(receiver, payload_sha=ANOTHER) == HTTPStatus.NO_CONTENT

    assert github.created_issues == []


def test_a_base_commit_without_checks_opens_nothing(
    receiver: Receiver, github: FakeGitHub
) -> None:
    github.latest_commit_sha = COMMIT
    github.checks_by_commit[COMMIT] = []

    assert deliver(receiver) == HTTPStatus.NO_CONTENT

    assert github.created_issues == []


@pytest.mark.parametrize(
    ("action", "branch"),
    [("requested", BASE), ("completed", "topic")],
)
def test_another_action_or_branch_opens_nothing(
    receiver: Receiver, github: FakeGitHub, action: str, branch: str
) -> None:
    github.latest_commit_sha = COMMIT
    github.checks_by_commit[COMMIT] = [failed()]

    assert deliver(receiver, action=action, branch=branch) == HTTPStatus.NO_CONTENT

    assert github.created_issues == []


def test_a_base_branch_falls_back_to_the_default_branch(
    github: FakeGitHub,
) -> None:
    router = Router(github, "wonka", "wonka/", None, lambda slug: [])  # type: ignore[arg-type]
    receiver = Receiver(SECRET, router, StepQueue(_ignore, _ignore))
    github.latest_commit_sha = COMMIT
    github.checks_by_commit[COMMIT] = [failed()]

    assert deliver(receiver) == HTTPStatus.ACCEPTED

    assert len(github.created_issues) == 1


def test_checks_that_cannot_be_read_are_reported(
    receiver: Receiver,
    github: FakeGitHub,
    capsys: pytest.CaptureFixture[str],
) -> None:
    github.latest_commit_sha = COMMIT
    github.checks_error = GitError("gh failed: HTTP 403")

    assert deliver(receiver) == HTTPStatus.ACCEPTED

    assert "the base branch's checks could not be read" in capsys.readouterr().err
    assert github.created_issues == []


def test_a_new_failing_commit_comments_on_the_open_marker_issue(
    receiver: Receiver, github: FakeGitHub
) -> None:
    github.latest_commit_sha = COMMIT
    github.checks_by_commit[COMMIT] = [failed()]
    assert deliver(receiver) == HTTPStatus.ACCEPTED
    (created,) = github.created_issues
    github.latest_commit_sha = ANOTHER
    github.checks_by_commit[ANOTHER] = [failed()]

    assert deliver(receiver) == HTTPStatus.ACCEPTED

    assert len(github.created_issues) == 1
    ((number, comment),) = github.replies
    assert number == created["reference"].number
    assert ANOTHER in comment
    assert "still fails" in comment
    assert "caused" in comment


def test_a_reported_commit_is_not_reported_again_after_its_issue_closed(
    receiver: Receiver, github: FakeGitHub
) -> None:
    github.latest_commit_sha = COMMIT
    github.checks_by_commit[COMMIT] = [failed()]
    assert deliver(receiver) == HTTPStatus.ACCEPTED
    (created,) = github.created_issues
    github.latest_commit_sha = ANOTHER
    github.checks_by_commit[ANOTHER] = [passed()]
    assert deliver(receiver) == HTTPStatus.ACCEPTED
    assert github.closed_issue_numbers == [created["reference"].number]

    github.latest_commit_sha = COMMIT
    github.checks_by_commit[COMMIT] = [failed()]
    assert deliver(receiver) == HTTPStatus.NO_CONTENT

    github.latest_commit_sha = THIRD
    github.checks_by_commit[THIRD] = [failed()]
    assert deliver(receiver) == HTTPStatus.ACCEPTED

    assert len(github.created_issues) == 2
    assert github.created_issues[-1]["reference"].number != created["reference"].number


def test_a_commit_only_named_as_green_is_reported_when_it_fails_later(
    receiver: Receiver, github: FakeGitHub
) -> None:
    github.latest_commit_sha = COMMIT
    github.checks_by_commit[COMMIT] = [failed()]
    assert deliver(receiver) == HTTPStatus.ACCEPTED
    github.latest_commit_sha = ANOTHER
    github.checks_by_commit[ANOTHER] = [passed()]
    assert deliver(receiver) == HTTPStatus.ACCEPTED

    github.checks_by_commit[ANOTHER] = [passed(), failed("late-suite")]
    assert deliver(receiver) == HTTPStatus.ACCEPTED

    assert len(github.created_issues) == 2
    assert ANOTHER in github.created_issues[-1]["body"]


def test_a_failed_check_that_skip_checks_names_opens_nothing(
    receiver: Receiver, github: FakeGitHub
) -> None:
    configure('[github]\nskip_checks = ["lint"]\n')
    github.latest_commit_sha = COMMIT
    github.checks_by_commit[COMMIT] = [failed("lint"), passed()]

    assert deliver(receiver) == HTTPStatus.NO_CONTENT

    assert github.created_issues == []


def test_all_passed_comments_on_and_closes_the_open_marker_issue(
    receiver: Receiver, github: FakeGitHub
) -> None:
    github.latest_commit_sha = COMMIT
    github.checks_by_commit[COMMIT] = [failed()]
    assert deliver(receiver) == HTTPStatus.ACCEPTED
    (created,) = github.created_issues
    github.latest_commit_sha = ANOTHER
    github.checks_by_commit[ANOTHER] = [passed()]

    assert deliver(receiver) == HTTPStatus.ACCEPTED

    ((number, comment),) = github.replies
    assert number == created["reference"].number
    assert ANOTHER in comment
    assert "passes every check" in comment
    assert github.closed_issue_numbers == [created["reference"].number]
    assert github.labelled == []


def test_all_passed_leaves_a_marker_issue_a_person_labelled_wonka_open(
    receiver: Receiver, github: FakeGitHub
) -> None:
    github.latest_commit_sha = COMMIT
    github.checks_by_commit[COMMIT] = [failed()]
    assert deliver(receiver) == HTTPStatus.ACCEPTED
    (created,) = github.created_issues
    number = created["reference"].number
    github.issue_labels[number] = {"wonka"}
    github.latest_commit_sha = ANOTHER
    github.checks_by_commit[ANOTHER] = [passed()]

    assert deliver(receiver) == HTTPStatus.ACCEPTED

    assert len(github.replies) == 1
    assert github.closed_issue_numbers == []
    assert [issue.reference.number for issue in github.labelled] == [number]


def test_a_final_status_on_the_base_branch_opens_the_marker_issue(
    receiver: Receiver, github: FakeGitHub
) -> None:
    github.latest_commit_sha = COMMIT
    github.statuses_by_commit[COMMIT] = [failed_status()]
    github.pull_requests_by_commit[COMMIT] = [PullRequest(7, PULL_REQUEST_URL)]

    assert deliver_status(receiver) == HTTPStatus.ACCEPTED

    (created,) = github.created_issues
    assert COMMIT in created["body"]
    assert "`ci/external`" in created["body"]
    assert RUN_URL in created["body"]
    assert PULL_REQUEST_URL in created["body"]
    assert github.added_labels == [(created["reference"].number, MARKER)]


def test_a_pending_status_on_the_base_branch_opens_nothing(
    receiver: Receiver, github: FakeGitHub
) -> None:
    github.latest_commit_sha = COMMIT
    github.statuses_by_commit[COMMIT] = [pending_status()]

    assert deliver_status(receiver, state="pending") == HTTPStatus.NO_CONTENT

    assert github.created_issues == []
