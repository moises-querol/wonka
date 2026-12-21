import pytest
from fake_github import FakeGitHub
from helpers import StoredPlan

from wonka.apply.cancel import cancel_check
from wonka.git import Comment, IssueReference, Trust
from wonka.workspace.issue import IssueLog


def test_cancel_uses_revisions_not_clock_order(
    plan: StoredPlan, github: FakeGitHub
) -> None:
    log = IssueLog.load(plan.workspace)
    log.begin_run("plan")
    reference = IssueReference.parse(log.data["issue"]["url"])
    old = Comment(
        101, "conversation", "owner", "OWNER", "/wonka cancel", "2099-01-01T00:00:00Z"
    )
    github.on_issue = [old]
    check = cancel_check(github, reference, None, log, Trust())  # type: ignore[arg-type]
    assert check() is False
    # GitHub's clock may be behind ours, and both comments may have the same time.
    github.on_issue.append(
        Comment(102, "conversation", "owner", "OWNER", "/wonka cancel", old.updated_at)
    )
    assert check() is True
    log.set(
        commands=[
            {
                "kind": "conversation",
                "id": 102,
                "command": "cancel",
                "outcome": "done",
                "updated_at": old.updated_at,
            }
        ]
    )
    assert check() is False


@pytest.mark.parametrize(
    ("kind", "association", "body"),
    [
        ("review_comment", "OWNER", "/wonka cancel"),
        ("review", "OWNER", "/wonka cancel"),
        ("conversation", "NONE", "/wonka cancel"),
        ("conversation", "OWNER", "/wonka cancel\n<!-- wonka -->"),
    ],
)
def test_only_trusted_conversation_cancels_are_seen(
    plan: StoredPlan, github: FakeGitHub, kind: str, association: str, body: str
) -> None:
    log = IssueLog.load(plan.workspace)
    log.begin_run("plan")
    reference = IssueReference.parse(log.data["issue"]["url"])
    check = cancel_check(github, reference, None, log, Trust())  # type: ignore[arg-type]
    github.on_issue = [Comment(101, kind, "person", association, body, "same second")]
    assert check() is False
