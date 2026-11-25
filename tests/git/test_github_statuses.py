from __future__ import annotations

import json

from fake_github import FakeGh

from wonka.bot import IDENTITY
from wonka.git import GitHub, UserAccount

ACCOUNT = UserAccount(IDENTITY)


def test_commit_statuses_keep_the_latest_of_each_context(gh: FakeGh) -> None:
    gh.responses = {
        "repos/acme/widgets/commits/abc123/statuses?per_page=100": json.dumps(
            [
                {"id": 2, "context": "wonka/read-check", "state": "success"},
                {"id": 1, "context": "wonka/read-check", "state": "pending"},
            ]
        )
    }

    (status,) = GitHub(ACCOUNT).commit_statuses("acme/widgets", "abc123")

    assert (status.id, status.name, status.passed) == (2, "wonka/read-check", True)


def test_set_commit_status_posts_the_read_check_state_to_the_commit(
    gh: FakeGh,
) -> None:
    gh.responses = {"repos/acme/widgets/statuses/c0ffee": "{}"}

    GitHub(ACCOUNT).set_commit_status("acme/widgets", "c0ffee", "pending", "Waits.")

    [arguments] = gh.calls
    assert "--paginate" not in arguments
    assert json.loads(gh.inputs[0] or "") == {
        "state": "pending",
        "description": "Waits.",
        "context": "wonka/read-check",
    }
