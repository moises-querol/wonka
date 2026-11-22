from __future__ import annotations

import hashlib
import hmac
import json
from http import HTTPStatus

import pytest
from fake_github import FakeGitHub
from helpers import FakeAgentRuns, configure

from wonka import settings
from wonka.git import Check, GitError, IssueReference, PullRequest
from wonka.serve.command import Receiver, StepQueue
from wonka.serve.events import Router
from wonka.serve.store import DeliveryStore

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
def receiver(github: FakeGitHub, store: DeliveryStore, slept: list[float]) -> Receiver:
    router = Router(github, "wonka", "wonka/", BASE, lambda slug: [])  # type: ignore[arg-type]
    return Receiver(
        SECRET, router, StepQueue(_ignore, _ignore), store, sleep=slept.append
    )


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
) -> str:
    """Deliver a check suite naming some commit of the base branch; route it."""
    body = json.dumps(
        {
            "repository": REPOSITORY,
            "action": action,
            "check_suite": {"head_branch": branch, "head_sha": payload_sha},
        }
    ).encode()
    return route(receiver, event, body)


def deliver_status(
    receiver: Receiver, *, state: str = "success", branch: str = BASE
) -> str:
    """Deliver a commit status naming the branches the commit is on; route it."""
    body = json.dumps(
        {
            "repository": REPOSITORY,
            "state": state,
            "sha": COMMIT,
            "branches": [{"name": branch}],
        }
    ).encode()
    return route(receiver, "status", body)


def route(receiver: Receiver, event: str, body: bytes) -> str:
    """Answer a delivery, then route it as the routing thread would."""
    assert receiver.deliver(event, signature(body), body) == HTTPStatus.ACCEPTED
    return receiver.route_next()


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

    assert deliver(receiver) != "no step"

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

    assert deliver(receiver, payload_sha=ANOTHER) != "no step"

    assert len(github.created_issues) == 1


def test_a_base_delivery_handled_again_after_a_crash_opens_no_second_issue(
    receiver: Receiver,
    github: FakeGitHub,
    store: DeliveryStore,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    github.latest_commit_sha = COMMIT
    github.checks_by_commit[COMMIT] = [failed()]

    def crash(identifiers: object) -> None:
        raise SystemExit  # the process dies before the delivery is done

    monkeypatch.setattr(store, "complete", crash)
    with pytest.raises(SystemExit):
        deliver(receiver)
    restarted = DeliveryStore(settings.workspace_root())
    after = Receiver(SECRET, receiver.router, StepQueue(_ignore, _ignore), restarted)

    assert after.recover() == 1
    assert after.route_next() == "no step"

    assert len(github.created_issues) == 1
    assert github.replies == []
    assert restarted.pending() == []


@pytest.mark.parametrize("checks", [[running()], [running(), passed()]])
def test_a_base_branch_whose_checks_only_run_opens_nothing(
    receiver: Receiver, github: FakeGitHub, checks: list[Check]
) -> None:
    github.latest_commit_sha = COMMIT
    github.checks_by_commit[COMMIT] = checks

    assert deliver(receiver, payload_sha=ANOTHER) == "no step"

    assert github.created_issues == []


def test_a_base_commit_without_checks_opens_nothing(
    receiver: Receiver, github: FakeGitHub
) -> None:
    github.latest_commit_sha = COMMIT
    github.checks_by_commit[COMMIT] = []

    assert deliver(receiver) == "no step"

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

    assert deliver(receiver, action=action, branch=branch) == "no step"

    assert github.created_issues == []


def test_a_base_branch_falls_back_to_the_default_branch(
    github: FakeGitHub, store: DeliveryStore
) -> None:
    router = Router(github, "wonka", "wonka/", None, lambda slug: [])  # type: ignore[arg-type]
    receiver = Receiver(SECRET, router, StepQueue(_ignore, _ignore), store)
    github.latest_commit_sha = COMMIT
    github.checks_by_commit[COMMIT] = [failed()]

    assert deliver(receiver) != "no step"

    assert len(github.created_issues) == 1


def test_checks_that_cannot_be_read_are_tried_again_then_dropped(
    receiver: Receiver,
    github: FakeGitHub,
    slept: list[float],
    capsys: pytest.CaptureFixture[str],
) -> None:
    github.latest_commit_sha = COMMIT
    github.checks_error = GitError("gh failed: HTTP 403")

    outcome = deliver(receiver)

    assert outcome.startswith("dropped delivery ")
    assert outcome.endswith(" after 5 attempts: gh failed: HTTP 403")
    assert slept == [2, 4, 8, 16]
    assert capsys.readouterr().err.splitlines()[-1] == f"check_suite: {outcome}"
    assert github.created_issues == []
    assert receiver.store.pending() == []


def test_a_new_failing_commit_comments_on_the_open_marker_issue(
    receiver: Receiver, github: FakeGitHub
) -> None:
    github.latest_commit_sha = COMMIT
    github.checks_by_commit[COMMIT] = [failed()]
    assert deliver(receiver) != "no step"
    (created,) = github.created_issues
    github.latest_commit_sha = ANOTHER
    github.checks_by_commit[ANOTHER] = [failed()]

    assert deliver(receiver) != "no step"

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
    assert deliver(receiver) != "no step"
    (created,) = github.created_issues
    github.latest_commit_sha = ANOTHER
    github.checks_by_commit[ANOTHER] = [passed()]
    assert deliver(receiver) != "no step"
    assert github.closed_issue_numbers == [created["reference"].number]

    github.latest_commit_sha = COMMIT
    github.checks_by_commit[COMMIT] = [failed()]
    assert deliver(receiver) == "no step"

    github.latest_commit_sha = THIRD
    github.checks_by_commit[THIRD] = [failed()]
    assert deliver(receiver) != "no step"

    assert len(github.created_issues) == 2
    assert github.created_issues[-1]["reference"].number != created["reference"].number


def test_a_commit_only_named_as_green_is_reported_when_it_fails_later(
    receiver: Receiver, github: FakeGitHub
) -> None:
    github.latest_commit_sha = COMMIT
    github.checks_by_commit[COMMIT] = [failed()]
    assert deliver(receiver) != "no step"
    github.latest_commit_sha = ANOTHER
    github.checks_by_commit[ANOTHER] = [passed()]
    assert deliver(receiver) != "no step"

    github.checks_by_commit[ANOTHER] = [passed(), failed("late-suite")]
    assert deliver(receiver) != "no step"

    assert len(github.created_issues) == 2
    assert ANOTHER in github.created_issues[-1]["body"]


def test_a_failed_check_that_skip_checks_names_opens_nothing(
    receiver: Receiver, github: FakeGitHub
) -> None:
    configure('[github]\nskip_checks = ["lint"]\n')
    github.latest_commit_sha = COMMIT
    github.checks_by_commit[COMMIT] = [failed("lint"), passed()]

    assert deliver(receiver) == "no step"

    assert github.created_issues == []


def test_all_passed_comments_on_and_closes_the_open_marker_issue(
    receiver: Receiver, github: FakeGitHub
) -> None:
    github.latest_commit_sha = COMMIT
    github.checks_by_commit[COMMIT] = [failed()]
    assert deliver(receiver) != "no step"
    (created,) = github.created_issues
    github.latest_commit_sha = ANOTHER
    github.checks_by_commit[ANOTHER] = [passed()]

    assert deliver(receiver) != "no step"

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
    assert deliver(receiver) != "no step"
    (created,) = github.created_issues
    number = created["reference"].number
    github.issue_labels[number] = {"wonka"}
    github.latest_commit_sha = ANOTHER
    github.checks_by_commit[ANOTHER] = [passed()]

    assert deliver(receiver) != "no step"

    assert len(github.replies) == 1
    assert github.closed_issue_numbers == []
    assert [issue.reference.number for issue in github.labelled] == [number]


def test_a_final_status_on_the_base_branch_opens_the_marker_issue(
    receiver: Receiver, github: FakeGitHub
) -> None:
    github.latest_commit_sha = COMMIT
    github.statuses_by_commit[COMMIT] = [failed_status()]
    github.pull_requests_by_commit[COMMIT] = [PullRequest(7, PULL_REQUEST_URL)]

    assert deliver_status(receiver) != "no step"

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

    assert deliver_status(receiver, state="pending") == "no step"

    assert github.created_issues == []
