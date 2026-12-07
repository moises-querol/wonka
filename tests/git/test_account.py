from __future__ import annotations

import json
import os
from datetime import UTC, datetime
from functools import partial
from pathlib import Path
from typing import Any

import jwt
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from fake_github import FakeGitHub
from helpers import (
    ISSUE_URL,
    FakeAgentRuns,
    StoredPlan,
    configure,
    git,
    read_log,
    verdict,
    writes,
)

from wonka import cli, settings
from wonka.apply import command as apply_command
from wonka.git import (
    Account,
    AppError,
    GitHub,
    GitHubApp,
    GitHubHost,
    Identity,
    UnreachableError,
    UserAccount,
    account,
    repository,
)
from wonka.plan import command as plan_command

NOW = 1_800_000_000.0
TOKEN_LIFETIME = 3600
APP_NAME = "wonka-test[bot]"


class FakeClock:
    def __init__(self) -> None:
        self.now = NOW

    def __call__(self) -> float:
        return self.now


class FakeApi:
    """Canned answers of GitHub's REST API to the App's requests."""

    def __init__(self, clock: FakeClock) -> None:
        self.clock = clock
        self.base_url = "https://api.github.com"
        self.urls: list[str] = []
        self.requests: list[tuple[str, str, dict[str, str], object]] = []
        self.issued: list[str] = []
        # What each token GitHub issues may do.
        self.permissions = {"issues": "write", "contents": "write"}
        self.answers: dict[tuple[str, str], tuple[int, object]] = {
            ("GET", "/app"): (200, {"slug": "wonka-test"}),
            ("GET", "/repos/acme/widgets/installation"): (200, {"id": 5}),
            ("GET", "/users/wonka-test%5Bbot%5D"): (200, {"id": 99}),
        }

    def __call__(
        self, method: str, url: str, headers: dict[str, str], body: bytes | None
    ) -> tuple[int, object]:
        assert url.startswith(self.base_url)
        self.urls.append(url)
        path = url.removeprefix(self.base_url)
        self.requests.append(
            (method, path, headers, json.loads(body) if body else None)
        )
        if (method, path) == ("POST", "/app/installations/5/access_tokens"):
            token = f"ghs_secret{len(self.issued)}"
            self.issued.append(token)
            expires = datetime.fromtimestamp(self.clock() + TOKEN_LIFETIME, UTC)
            return 201, {
                "token": token,
                "expires_at": expires.isoformat(),
                "permissions": self.permissions,
            }
        return self.answers.get((method, path), (404, None))


@pytest.fixture
def key() -> rsa.RSAPrivateKey:
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


@pytest.fixture
def key_file(key: rsa.RSAPrivateKey, tmp_path: Path) -> Path:
    path = tmp_path / "app.pem"
    path.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    return path


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock()


@pytest.fixture
def api(clock: FakeClock) -> FakeApi:
    return FakeApi(clock)


@pytest.fixture
def app(key_file: Path, api: FakeApi, clock: FakeClock) -> GitHubApp:
    return GitHubApp("123", key_file, transport=api, clock=clock)


@pytest.fixture
def app_settings(
    key_file: Path,
    api: FakeApi,
    clock: FakeClock,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Set both App settings, with GitHub's answers canned."""
    configure(f'[github]\napp_id = 123\napp_key_file = "{key_file}"\n')
    monkeypatch.setattr(
        settings, "GitHubApp", partial(GitHubApp, transport=api, clock=clock)
    )


def test_tokens_are_limited_to_one_repository_and_requested_with_a_jwt(
    app: GitHubApp, api: FakeApi, key: rsa.RSAPrivateKey
) -> None:
    assert app.environment("acme/widgets") == {"GH_TOKEN": "ghs_secret0"}

    method, path, headers, body = api.requests[-1]
    assert (method, path, body) == (
        "POST",
        "/app/installations/5/access_tokens",
        {"repositories": ["widgets"]},
    )
    token = headers["Authorization"].removeprefix("Bearer ")
    claims = jwt.decode(
        token,
        key.public_key(),
        algorithms=["RS256"],
        options={"verify_iat": False, "verify_exp": False},
    )
    assert claims == {"iss": "123", "iat": NOW - 60, "exp": NOW + 540}


def test_an_owner_token_only_reads_issues_of_the_organisation_installation(
    app: GitHubApp, api: FakeApi
) -> None:
    api.answers[("GET", "/orgs/acme/installation")] = (200, {"id": 5})

    assert app.environment("acme") == {"GH_TOKEN": "ghs_secret0"}

    method, path, _, body = api.requests[-1]
    assert (method, path, body) == (
        "POST",
        "/app/installations/5/access_tokens",
        {"permissions": {"issues": "read"}},
    )


def test_an_owner_token_falls_back_to_the_user_installation(
    app: GitHubApp, api: FakeApi
) -> None:
    api.answers[("GET", "/users/octocat/installation")] = (200, {"id": 5})

    assert app.environment("octocat") == {"GH_TOKEN": "ghs_secret0"}


def test_an_app_not_installed_for_the_owner_is_named(app: GitHubApp) -> None:
    with pytest.raises(AppError) as raised:
        app.environment("acme")

    assert "not installed on acme" in str(raised.value)
    assert "https://github.com/apps/wonka-test/installations/new" in str(raised.value)


def test_enterprise_app_uses_its_api_token_email_and_installation_url(
    key_file: Path, api: FakeApi, clock: FakeClock
) -> None:
    host = GitHubHost("https://octocorp.ghe.com")
    api.base_url = "https://api.octocorp.ghe.com"
    app = GitHubApp("123", key_file, transport=api, clock=clock, host=host)

    assert app.environment("acme/widgets") == {
        "GH_HOST": "octocorp.ghe.com",
        "GH_ENTERPRISE_TOKEN": "ghs_secret0",
    }
    assert api.urls[-1] == (
        "https://api.octocorp.ghe.com/app/installations/5/access_tokens"
    )
    assert app.identity("acme/widgets") == Identity(
        APP_NAME, f"99+{APP_NAME}@users.noreply.octocorp.ghe.com"
    )
    with pytest.raises(AppError) as raised:
        app.environment("other/gadgets")
    assert "https://octocorp.ghe.com/apps/wonka-test/installations/new" in str(
        raised.value
    )


def test_enterprise_app_uses_the_ghes_api_path(
    key_file: Path, api: FakeApi, clock: FakeClock
) -> None:
    host = GitHubHost("https://ghe.example.com")
    api.base_url = "https://ghe.example.com/api/v3"
    app = GitHubApp("123", key_file, transport=api, clock=clock, host=host)

    app.environment("acme/widgets")

    assert api.urls[0] == "https://ghe.example.com/api/v3/app"
    assert api.urls[-1] == (
        "https://ghe.example.com/api/v3/app/installations/5/access_tokens"
    )


def test_a_token_is_reused_until_five_minutes_before_it_expires(
    app: GitHubApp, api: FakeApi, clock: FakeClock
) -> None:
    first = app.environment("acme/widgets")
    clock.now += TOKEN_LIFETIME - 301
    assert app.environment("acme/widgets") == first
    clock.now += 2
    assert app.environment("acme/widgets") == {"GH_TOKEN": "ghs_secret1"}
    assert api.issued == ["ghs_secret0", "ghs_secret1"]


def test_a_token_s_permissions_are_kept_for_its_repository(
    app: GitHubApp, api: FakeApi
) -> None:
    assert app.permissions("acme/widgets") == {"issues": "write", "contents": "write"}
    api.permissions = {"issues": "read"}

    # The token in hand still holds what it was issued with.
    assert app.permissions("acme/widgets")["issues"] == "write"
    assert api.issued == ["ghs_secret0"]


def test_the_identity_is_the_app_s_bot_account(app: GitHubApp) -> None:
    assert app.name() == APP_NAME
    assert app.identity("acme/widgets") == Identity(
        APP_NAME, f"99+{APP_NAME}@users.noreply.github.com"
    )


def test_an_app_not_installed_on_the_repository_is_named(
    app: GitHubApp, api: FakeApi
) -> None:
    del api.answers[("GET", "/repos/acme/widgets/installation")]

    with pytest.raises(AppError) as raised:
        app.environment("acme/widgets")

    assert "not installed on acme/widgets" in str(raised.value)
    assert "https://github.com/apps/wonka-test/installations/new" in str(raised.value)


@pytest.mark.parametrize("status", [401, 404])
def test_an_id_and_key_that_do_not_match_are_reported(
    app: GitHubApp, api: FakeApi, status: int
) -> None:
    api.answers[("GET", "/app")] = (status, None)

    with pytest.raises(AppError, match="they do not match"):
        app.environment("acme/widgets")


def test_a_key_file_that_cannot_be_read_is_named(tmp_path: Path) -> None:
    missing = tmp_path / "missing.pem"

    with pytest.raises(AppError, match=f"app_key_file {missing} cannot be read"):
        GitHubApp("123", missing)


def test_a_key_file_without_a_private_key_is_named(tmp_path: Path) -> None:
    path = tmp_path / "app.pem"
    path.write_text("not a key", encoding="utf-8")

    with pytest.raises(AppError, match=f"app_key_file {path} does not hold"):
        GitHubApp("123", path).environment("acme/widgets")


def test_without_app_settings_wonka_acts_as_the_user() -> None:
    account = settings.github_account()

    assert isinstance(account, UserAccount)
    assert account.environment("acme/widgets") == {}
    assert account.name() == "wonka[bot]"


@pytest.mark.parametrize(
    ("present", "missing"),
    [("app_id = 123", "app_key_file"), ('app_key_file = "app.pem"', "app_id")],
)
def test_one_app_setting_alone_stops_the_cli(
    present: str,
    missing: str,
    capsys: pytest.CaptureFixture[str],
) -> None:
    configure(f"[github]\n{present}\n")

    with pytest.raises(SystemExit, match="2"):
        cli.main(["plan", ISSUE_URL])

    assert f"needs `{missing}` too" in capsys.readouterr().err


def test_a_missing_key_file_stops_the_cli(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    configure(f'[github]\napp_id = 123\napp_key_file = "{tmp_path / "gone.pem"}"\n')

    with pytest.raises(SystemExit, match="2"):
        cli.main(["plan", ISSUE_URL])

    assert f"app_key_file {tmp_path / 'gone.pem'}" in capsys.readouterr().err


@pytest.mark.parametrize(
    ("answer", "message"),
    [
        ((("GET", "/app"), (401, None)), "they do not match"),
        (
            (("GET", "/repos/acme/widgets/installation"), (404, None)),
            "not installed on acme/widgets",
        ),
    ],
)
def test_github_refusing_the_app_stops_plan_before_cloning(
    app_settings: None,
    api: FakeApi,
    answer: tuple[tuple[str, str], tuple[int, object]],
    message: str,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    key, value = answer
    api.answers[key] = value

    with pytest.raises(SystemExit, match="2"):
        cli.main(["plan", ISSUE_URL])

    assert message in capsys.readouterr().err
    assert not (tmp_path / "workspace").exists()


def test_gh_receives_the_installation_token_in_its_environment(
    app: GitHubApp, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[tuple[list[str], dict[str, str]]] = []

    def fake_run(
        arguments: list[str],
        *,
        timeout: int,
        environment: dict[str, str],
        stdin: str | None = None,
    ) -> str:
        calls.append((arguments, environment))
        return "[]"

    monkeypatch.setattr("wonka.git.github.run", fake_run)

    GitHub(app).labelled_issues("acme/widgets", "wonka")

    ((arguments, environment),) = calls
    assert environment == {"GH_TOKEN": "ghs_secret0"}
    assert not any("ghs_secret" in argument for argument in arguments)


def test_an_app_run_commits_signs_and_authenticates_as_the_app(
    app_settings: None,
    planned_issue: str,
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
    suite_results: list[object],
    origin: Path,
    api: FakeApi,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    network: list[dict[str, str]] = []
    real_run = repository.run

    def recording_run(arguments: list[str], **options: Any) -> str:
        if arguments[1] in {"clone", "fetch", "push"}:
            network.append(dict(options["environment"]))
        return real_run(arguments, **options)

    monkeypatch.setattr(repository, "run", recording_run)
    monkeypatch.setattr(
        apply_command,
        "GitHub",
        lambda account: setattr(github, "account", account) or github,
    )
    assert cli.main(["plan", planned_issue, "--debug"]) == 0
    plan = StoredPlan(tmp_path / "workspace" / "acme" / "widgets" / "42")
    agent_runs.script = [writes("feature.py"), verdict(), lambda tools: "Clean."]

    assert cli.main(["apply", str(plan), "--debug"]) == 0

    branch = read_log(plan)["branch"]
    people = git(origin, "log", "--format=%an <%ae> / %cn", f"main..{branch}")
    assert people == f"{APP_NAME} <99+{APP_NAME}@users.noreply.github.com> / {APP_NAME}"
    assert github.created[0]["body"].endswith(f"— {APP_NAME}")
    # One token for each command, each used by every git network command.
    assert api.issued == ["ghs_secret0", "ghs_secret1"]
    assert {env["GH_TOKEN"] for env in network} == set(api.issued)
    debug = capsys.readouterr().err
    log_text = json.dumps(read_log(plan))
    for text in (log_text, debug):
        assert "ghs_secret" not in text
        assert "PRIVATE KEY" not in text
    assert "GH_TOKEN" not in os.environ


def test_plan_reads_the_issue_and_clones_as_the_app(
    app_settings: None,
    planned_issue: str,
    api: FakeApi,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    accounts: list[Account] = []
    fake = plan_command.GitHub

    def recording(account: Account) -> object:
        accounts.append(account)
        return fake(account)

    monkeypatch.setattr(plan_command, "GitHub", recording)

    assert cli.main(["plan", planned_issue]) == 0

    (account,) = accounts
    assert isinstance(account, GitHubApp)
    assert api.issued == ["ghs_secret0"]


class FlakyApi:
    """Give each of `answers` in turn, an exception being raised, then the API's."""

    def __init__(self, api: FakeApi, *answers: int | Exception) -> None:
        self.api = api
        self.answers = list(answers)
        self.calls = 0

    def __call__(
        self, method: str, url: str, headers: dict[str, str], body: bytes | None
    ) -> tuple[int, object]:
        self.calls += 1
        if self.answers:
            answer = self.answers.pop(0)
            if isinstance(answer, Exception):
                raise answer
            return answer, None
        return self.api(method, url, headers, body)


@pytest.fixture
def waits(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    waited: list[float] = []
    monkeypatch.setattr(account, "sleep", waited.append)
    return waited


@pytest.mark.parametrize("answer", [503, 429, UnreachableError("no route")], ids=str)
def test_a_passing_failure_of_the_api_is_retried(
    key_file: Path,
    api: FakeApi,
    clock: FakeClock,
    waits: list[float],
    answer: int | Exception,
) -> None:
    flaky = FlakyApi(api, answer)
    app = GitHubApp("123", key_file, transport=flaky, clock=clock)

    assert app.name() == "wonka-test[bot]"
    assert flaky.calls == 2
    assert len(waits) == 1


def test_a_refused_key_is_not_retried(
    key_file: Path, api: FakeApi, clock: FakeClock, waits: list[float]
) -> None:
    flaky = FlakyApi(api, 401)
    app = GitHubApp("123", key_file, transport=flaky, clock=clock)

    with pytest.raises(AppError, match="do not match"):
        app.name()

    assert flaky.calls == 1
    assert waits == []


def test_the_api_stays_busy_past_the_retries(
    key_file: Path, api: FakeApi, clock: FakeClock, waits: list[float]
) -> None:
    flaky = FlakyApi(api, *[503] * 9)
    app = GitHubApp("123", key_file, transport=flaky, clock=clock)

    with pytest.raises(AppError, match="503"):
        app.name()

    assert flaky.calls == 4
    assert len(waits) == 3
