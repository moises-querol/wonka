from __future__ import annotations

import json

import pytest
from fake_github import FakeGh

from wonka.bot import IDENTITY
from wonka.git import GitError, Pusher, UserAccount, github
from wonka.git.github import GitHub

ACCOUNT = UserAccount(IDENTITY)
HEAD = "c" * 40
COLLABORATOR_PATH = "repos/acme/widgets/collaborators/alice"
OUTSIDE_PATH = "repos/acme/widgets/collaborators?affiliation=outside&per_page=100"


def _activity(after: str, login: str, kind: str = "User") -> dict[str, object]:
    return {
        "before": "b" * 40,
        "after": after,
        "ref": "refs/heads/wonka/42-x",
        "activity_type": "push",
        "actor": {"login": login, "type": kind},
    }


def test_the_pusher_of_the_head_is_read_from_the_repositorys_activity(
    gh: FakeGh,
) -> None:
    gh.responses = {
        "repos/acme/widgets/activity": json.dumps(
            [_activity(HEAD, "alice"), _activity("d" * 40, "wonka-app[bot]", "Bot")]
        )
    }

    found = GitHub(ACCOUNT).pusher("acme/widgets", "wonka/42-x", HEAD)

    assert found == Pusher("alice", bot=False)
    assert "ref=refs/heads/wonka/42-x" in gh.calls[0]


def test_a_bots_push_and_an_unrecorded_one_are_told_apart(gh: FakeGh) -> None:
    gh.responses = {
        "repos/acme/widgets/activity": json.dumps(
            [_activity(HEAD, "wonka-app[bot]", "Bot")]
        )
    }

    assert GitHub(ACCOUNT).pusher("acme/widgets", "wonka/42-x", HEAD) == Pusher(
        "wonka-app[bot]", bot=True
    )
    assert GitHub(ACCOUNT).pusher("acme/widgets", "wonka/42-x", "e" * 40) is None


class _Roles(FakeGh):
    """Answer the role lookups; a collaborator path not listed is a 404."""

    def __init__(self, responses: dict[str, str], missing: tuple[str, ...]) -> None:
        super().__init__(responses)
        self.missing = missing

    def __call__(
        self,
        arguments: list[str],
        *,
        timeout: int,
        environment: dict[str, str],
        stdin: str | None = None,
    ) -> str:
        if any(path in arguments for path in self.missing):
            self.calls.append(arguments)
            raise GitError("gh failed: Not Found (HTTP 404)")
        return super().__call__(
            arguments, timeout=timeout, environment=environment, stdin=stdin
        )


@pytest.mark.parametrize(
    ("owner_type", "outside", "missing", "role"),
    [
        ("Organization", [], (), "MEMBER"),
        ("Organization", [{"login": "Alice"}], (), "COLLABORATOR"),
        ("User", [], (), "COLLABORATOR"),
        ("Organization", [], (COLLABORATOR_PATH,), "NONE"),
    ],
)
def test_an_accounts_role_is_named_as_a_comments_would_be(
    monkeypatch: pytest.MonkeyPatch,
    owner_type: str,
    outside: list[dict[str, str]],
    missing: tuple[str, ...],
    role: str,
) -> None:
    fake = _Roles(
        {
            COLLABORATOR_PATH: "",
            "repos/acme/widgets": json.dumps({"owner": {"type": owner_type}}),
            OUTSIDE_PATH: json.dumps(outside),
        },
        missing,
    )
    monkeypatch.setattr(github, "run", fake)

    assert GitHub(ACCOUNT).association("acme/widgets", "alice") == role


def test_the_repositorys_owner_is_its_owner_without_a_request(gh: FakeGh) -> None:
    assert GitHub(ACCOUNT).association("acme/widgets", "Acme") == "OWNER"
    assert gh.calls == []
