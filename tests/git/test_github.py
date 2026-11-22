from __future__ import annotations

import base64
import json

import pytest
from fake_github import FakeGh

from wonka.bot import IDENTITY
from wonka.git import (
    GitError,
    GitHub,
    GitHubHost,
    NotFoundError,
    UserAccount,
    default_branch,
    github,
    process,
    remote_has_branch,
)

ACCOUNT = UserAccount(IDENTITY)


def test_current_user_reads_the_authenticated_login(gh: FakeGh) -> None:
    gh.responses = {"user": json.dumps({"login": "octocat"})}

    assert GitHub(ACCOUNT).current_user() == "octocat"
    assert gh.calls[0][-1] == "user"
    assert "--hostname" not in gh.calls[0]


def test_enterprise_api_calls_target_the_configured_host(gh: FakeGh) -> None:
    host = GitHubHost("https://ghe.example.com")
    gh.responses = {"user": json.dumps({"login": "octocat"})}

    assert GitHub(UserAccount(IDENTITY, host)).current_user() == "octocat"
    call = gh.calls[0]
    assert call[call.index("--hostname") + 1] == "ghe.example.com"
    assert gh.environments == [{"GH_HOST": "ghe.example.com"}]


def test_contents_decodes_base64_from_the_default_branch(gh: FakeGh) -> None:
    gh.responses = {
        "repos/acme/widgets/contents/uv.lock?ref=main": json.dumps(
            {"encoding": "base64", "content": base64.b64encode(b"lock data").decode()}
        )
    }

    assert GitHub(ACCOUNT).contents("acme/widgets", "uv.lock", "main") == b"lock data"


def test_contents_decodes_base64_that_github_breaks_into_lines(gh: FakeGh) -> None:
    data = b"version = 1\n" * 20
    encoded = base64.b64encode(data).decode()
    lines = "".join(f"{encoded[i : i + 60]}\n" for i in range(0, len(encoded), 60))
    gh.responses = {
        "repos/acme/widgets/contents/uv.lock?ref=main": json.dumps(
            {"encoding": "base64", "content": lines}
        )
    }

    assert GitHub(ACCOUNT).contents("acme/widgets", "uv.lock", "main") == data


@pytest.mark.parametrize(
    "payload",
    [
        {"encoding": "none", "content": "bG9jaw=="},
        {"encoding": "base64", "content": "not base64!"},
        {"encoding": "base64"},
    ],
)
def test_contents_rejects_missing_or_invalid_data(
    gh: FakeGh, payload: dict[str, str]
) -> None:
    gh.responses = {"repos/acme/widgets/contents/uv.lock?ref=main": json.dumps(payload)}

    with pytest.raises(GitError, match=r"contents for uv\.lock"):
        GitHub(ACCOUNT).contents("acme/widgets", "uv.lock", "main")


def test_ls_remote_uses_gh_credentials_and_forwards_the_account_environment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[tuple[list[str], dict[str, str] | None]] = []

    def run(
        arguments: list[str], *, timeout: int, environment: dict[str, str] | None = None
    ) -> str:
        calls.append((arguments, environment))
        return "ref: refs/heads/trunk\tHEAD\nabc123\tHEAD\n"

    monkeypatch.setattr(process, "run", run)

    branch = default_branch(
        "https://github.com/acme/widgets.git", environment={"GH_TOKEN": "account"}
    )

    assert branch == "trunk"
    arguments, environment = calls[0]
    assert "ls-remote" in arguments
    assert "--symref" in arguments
    assert not any("credential" in argument for argument in arguments)
    assert environment == {**process.CREDENTIALS, "GH_TOKEN": "account"}
    assert all("account" not in argument for argument in arguments)


def test_ls_remote_rejects_an_answer_without_a_default_branch(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(process, "run", lambda *args, **kwargs: "abc123\tHEAD\n")

    with pytest.raises(GitError, match="no default branch"):
        default_branch("https://github.com/acme/widgets.git")


@pytest.mark.parametrize(
    ("answer", "found"), [("abc\trefs/heads/dev\n", True), ("", False)]
)
def test_remote_has_branch_asks_for_that_one_head(
    monkeypatch: pytest.MonkeyPatch, answer: str, found: bool
) -> None:
    calls: list[list[str]] = []

    def run(arguments: list[str], **kwargs: object) -> str:
        calls.append(arguments)
        return answer

    monkeypatch.setattr(process, "run", run)

    assert remote_has_branch("https://github.com/acme/widgets.git", "dev") is found
    assert calls[0][-2:] == ["https://github.com/acme/widgets.git", "refs/heads/dev"]


def test_a_404_is_told_apart_from_other_failures(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def missing(arguments: list[str], **kwargs: object) -> str:
        raise GitError("gh failed: gh: Not Found (HTTP 404)")

    monkeypatch.setattr(github, "run", missing)

    with pytest.raises(NotFoundError):
        GitHub(ACCOUNT).edit_comment("acme/widgets", 9, "status")


def test_latest_commit_reads_the_head_of_a_branch(gh: FakeGh) -> None:
    gh.responses = {
        "repos/acme/widgets/branches/main": json.dumps({"commit": {"sha": "abc123"}})
    }

    assert GitHub(ACCOUNT).latest_commit("acme/widgets", "main") == "abc123"
    assert gh.calls[0][-1] == "repos/acme/widgets/branches/main"
