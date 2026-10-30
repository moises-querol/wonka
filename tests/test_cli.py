from __future__ import annotations

import tomllib
from pathlib import Path
from typing import Any

import anthropic
import httpx2
import openai
import pytest
from helpers import ISSUE_URL, FakeAgentRuns, configure, printed, steps
from langchain_core.exceptions import (
    ModelAPIError,
    ModelAuthenticationError,
    ModelConnectionError,
    ModelError,
    ModelNotFoundError,
    ModelRateLimitError,
    ModelTimeoutError,
)

from wonka import cli, git, models
from wonka.agent import StepLimitError
from wonka.cli import COMMANDS
from wonka.plan import command as plan_command


class FakeAnthropicInvalidRequestError(Exception):
    """Test double for the exception exposed by langchain-anthropic."""


def test_cli_names_the_missing_provider_key(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("WONKA_MODEL", "claude-sonnet-4-5")
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.setattr(cli, "load_dotenv", lambda *args: None)

    with pytest.raises(SystemExit, match="2"):
        cli.main(["plan", ISSUE_URL])

    assert capsys.readouterr().err == (
        "wonka: error: ANTHROPIC_API_KEY is required. Add it to .env or export it.\n"
    )


@pytest.mark.parametrize("command", ["plan", "apply", "work"])
def test_invalid_host_stops_before_github_or_model_work(
    command: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    configure('[github]\nurl = "http://ghe.example.com"\n')

    def unexpected(*args: object, **kwargs: object) -> None:
        raise AssertionError("work started before host validation")

    monkeypatch.setattr(cli, "model_settings", unexpected)
    monkeypatch.setattr(cli.plan_command, "run", unexpected)
    monkeypatch.setattr(cli.apply_command, "run", unexpected)
    monkeypatch.setattr(cli.work_command, "run", unexpected)
    arguments = {
        "plan": ["plan", ISSUE_URL],
        "apply": ["apply", "plan.md"],
        "work": ["work", "acme/widgets"],
    }

    with pytest.raises(SystemExit, match="2"):
        cli.main(arguments[command])

    assert "[github] has url 'http://ghe.example.com'" in capsys.readouterr().err


def test_cli_prints_usage_only_for_wrong_arguments(
    capsys: pytest.CaptureFixture[str],
) -> None:
    with pytest.raises(SystemExit, match="2"):
        cli.main(["plan"])

    err = capsys.readouterr().err
    assert err.startswith("usage: wonka plan")
    assert "the following arguments are required: issue" in err


def test_help_lists_every_command_and_flag(
    capsys: pytest.CaptureFixture[str],
) -> None:
    with pytest.raises(SystemExit, match="0"):
        cli.main(["--help"])

    out = capsys.readouterr().out
    assert out.startswith(
        "Turn GitHub issues into reviewed pull requests\n\n"
        "Usage:\n  wonka [flags]\n  wonka [command]\n\nAvailable Commands:\n"
    )
    for command in COMMANDS:
        assert any(
            line.split()[:1] == [command] and len(line.split()) > 1
            for line in out.splitlines()
        ), f"{command} is not listed with a summary"
    assert "  -v, --version   version for wonka\n" in out
    assert out.endswith(
        'Use "wonka [command] --help" for more information about a command.\n'
    )


def test_command_help_keeps_its_own_usage(
    capsys: pytest.CaptureFixture[str],
) -> None:
    with pytest.raises(SystemExit, match="0"):
        cli.main(["plan", "--help"])

    assert capsys.readouterr().out.startswith("usage: wonka plan")


@pytest.mark.parametrize("command", ["status", "clean"])
def test_local_commands_require_no_provider_key(
    command: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("OPENAI_API_KEY")
    monkeypatch.setattr(cli, "load_dotenv", lambda *args: None)

    def unexpected(*args: object) -> None:
        raise AssertionError("model settings must not be resolved")

    monkeypatch.setattr(cli, "model_settings", unexpected)

    assert cli.main([command]) == 0


def test_cli_reports_unavailable_model(
    planned_issue: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(
        models.ModelFactory,
        "create",
        lambda *args: (_ for _ in ()).throw(ModelNotFoundError("not found")),
    )

    with pytest.raises(SystemExit, match="2"):
        cli.main(["plan", planned_issue])

    assert "WONKA_MODEL" in capsys.readouterr().err


def test_cli_reports_rate_limit(
    planned_issue: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(
        models.ModelFactory,
        "create",
        lambda *args: (_ for _ in ()).throw(ModelRateLimitError("rate limited")),
    )

    with pytest.raises(SystemExit, match="2"):
        cli.main(["plan", planned_issue])

    assert "billing settings" in capsys.readouterr().err


@pytest.mark.parametrize(
    ("error", "message"),
    [
        (ModelAuthenticationError("bad key"), "rejected the API key"),
        (ModelTimeoutError("timed out"), "raise timeout_seconds"),
        (ModelConnectionError("no route"), "unavailable: no route. Run the command"),
        (ModelAPIError("overloaded"), "unavailable: overloaded. Run the command"),
        (ModelError("odd"), "The model request failed: odd"),
    ],
)
def test_cli_reports_other_model_failures_without_a_traceback(
    planned_issue: str,
    agent_runs: FakeAgentRuns,
    capsys: pytest.CaptureFixture[str],
    error: ModelError,
    message: str,
) -> None:
    agent_runs.error = error

    with pytest.raises(SystemExit, match="2"):
        cli.main(["plan", planned_issue])

    assert message in " ".join(capsys.readouterr().err.split())


def test_cli_reports_anthropic_insufficient_credit(
    planned_issue: str,
    agent_runs: FakeAgentRuns,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    agent_runs.error = FakeAnthropicInvalidRequestError(
        "Your credit balance is too low to access the Anthropic API."
    )
    monkeypatch.setenv("WONKA_MODEL", "claude-sonnet-4-5")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
    monkeypatch.setattr(
        cli, "AnthropicInvalidRequestError", FakeAnthropicInvalidRequestError
    )

    with pytest.raises(SystemExit, match="2"):
        cli.main(["plan", planned_issue])

    assert "Purchase credits" in capsys.readouterr().err


def _status_error(sdk: Any, status: int, message: str) -> Exception:
    request = httpx2.Request("POST", "https://api.example.com/v1/messages")
    response = httpx2.Response(status, request=request)
    return sdk.APIStatusError(message, response=response, body=None)


@pytest.mark.parametrize("sdk", [anthropic, openai])
@pytest.mark.parametrize(
    ("status", "message"),
    [
        (402, "out of credit"),
        (418, "rejected the request: I'm a teapot"),
    ],
)
def test_cli_reports_unclassified_provider_statuses_without_a_traceback(
    planned_issue: str,
    agent_runs: FakeAgentRuns,
    capsys: pytest.CaptureFixture[str],
    sdk: Any,
    status: int,
    message: str,
) -> None:
    agent_runs.error = _status_error(sdk, status, "I'm a teapot")

    with pytest.raises(SystemExit, match="2"):
        cli.main(["plan", planned_issue])

    assert message in " ".join(capsys.readouterr().err.split())


def test_cli_reports_other_anthropic_invalid_requests(
    planned_issue: str,
    agent_runs: FakeAgentRuns,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    agent_runs.error = FakeAnthropicInvalidRequestError("unsupported parameter")
    monkeypatch.setenv("WONKA_MODEL", "claude-sonnet-4-5")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
    monkeypatch.setattr(
        cli, "AnthropicInvalidRequestError", FakeAnthropicInvalidRequestError
    )

    with pytest.raises(SystemExit, match="2"):
        cli.main(["plan", planned_issue])

    err = capsys.readouterr().err
    assert "unsupported parameter" in err
    assert "credit" not in err


def test_cli_reports_git_failures(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    class FailingGitHub:
        def __init__(self, account: object) -> None:
            pass

        def issue(self, reference: object) -> object:
            raise git.GitError("gh failed: HTTP 404: Not Found")

    monkeypatch.setattr(plan_command, "GitHub", FailingGitHub)

    with pytest.raises(SystemExit, match="2"):
        cli.main(["plan", ISSUE_URL])

    assert "HTTP 404" in capsys.readouterr().err


def test_cli_rejects_a_plan_argument_that_is_not_an_issue_url(
    capsys: pytest.CaptureFixture[str],
) -> None:
    with pytest.raises(SystemExit, match="2"):
        cli.main(["plan", "design.md"])

    assert "Not a GitHub issue URL" in capsys.readouterr().err


def test_ollama_requires_no_api_key(
    planned_issue: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("WONKA_MODEL", "ollama:qwen3")
    monkeypatch.delenv("OPENAI_API_KEY")
    monkeypatch.setattr(cli, "load_dotenv", lambda *args: None)

    assert cli.main(["plan", planned_issue]) == 0


def test_empty_settings_fall_back_to_defaults(
    planned_issue: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    captured: list[tuple[object, ...]] = []

    def fake_create(*args: object) -> object:
        captured.append(args)
        return object()

    monkeypatch.setenv("WONKA_MODEL", "")
    monkeypatch.setattr(cli, "load_dotenv", lambda *args: None)
    monkeypatch.setattr(models.ModelFactory, "create", fake_create)

    assert cli.main(["plan", planned_issue]) == 0
    (settings_used,) = captured
    assert settings_used == (
        models.ModelSettings(
            models.builtin_providers()["openai"], "gpt-5.6-Terra", "medium", 120, 20
        ),
    )


def test_cli_loads_dotenv_from_current_directory(
    planned_issue: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / ".env").write_text("WONKA_MODEL=ollama:from-dotenv\n", "utf-8")
    captured: list[tuple[Any, ...]] = []

    def fake_create(*args: object) -> object:
        captured.append(args)
        return object()

    monkeypatch.setenv("WONKA_MODEL", "placeholder")
    monkeypatch.delenv("WONKA_MODEL")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(models.ModelFactory, "create", fake_create)

    assert cli.main(["plan", planned_issue]) == 0
    assert captured[0][0].label == "ollama:from-dotenv"


def test_cli_reports_the_step_limit(
    planned_issue: str,
    agent_runs: FakeAgentRuns,
    capsys: pytest.CaptureFixture[str],
) -> None:
    agent_runs.error = StepLimitError("out of steps")

    with pytest.raises(SystemExit, match="2"):
        cli.main(["plan", planned_issue])

    assert "Raise its role's limit in [max_agent_steps]" in capsys.readouterr().err


def test_variables_the_config_file_replaced_stop_the_cli(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("WONKA_MAX_ROUNDS", "3")
    monkeypatch.setenv("WONKA_REVIEW_MODEL", "claude-sonnet-4-5")
    monkeypatch.setattr(cli, "load_dotenv", lambda *args: None)

    with pytest.raises(SystemExit, match="2"):
        cli.main(["plan", ISSUE_URL])

    error = " ".join(capsys.readouterr().err.split())
    assert "WONKA_REVIEW_MODEL is now review in [roles]" in error
    assert "WONKA_MAX_ROUNDS is now max_rounds in [apply]" in error


def test_an_empty_retired_variable_is_ignored(
    planned_issue: str, agent_runs: FakeAgentRuns, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("WONKA_MAX_ROUNDS", "")

    assert cli.main(["plan", planned_issue]) == 0


def test_commands_log_only_their_steps_without_debug(
    planned_issue: str, capsys: pytest.CaptureFixture[str]
) -> None:
    assert cli.main(["plan", planned_issue]) == 0

    output = capsys.readouterr()
    assert output.err == ""
    assert printed(output.out)[-1].endswith("plan.md")
    logged = steps(output.out)
    assert logged[0].startswith("issue #42 'Add a feature' with 2 comments; workspace")
    assert logged[1:] == ["planning agent: started, limit of 20 steps"]


def test_debug_logs_every_detail(
    planned_issue: str, capsys: pytest.CaptureFixture[str]
) -> None:
    assert cli.main(["plan", planned_issue, "--debug"]) == 0

    output = capsys.readouterr()
    assert printed(output.out)[-1].endswith("plan.md")
    logged = steps(output.out)
    assert logged[0].startswith("issue #42 'Add a feature' with 2 comments; workspace")
    assert any(step.startswith("$ git ") and " clone " in step for step in logged)
    assert "planning agent: started, limit of 20 steps" in logged
    assert any(step.startswith("plan: wrote 17 characters to") for step in logged)


def test_doctor_wires_url_models_debug_and_the_discovered_dotenv(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured: list[Any] = []
    monkeypatch.setattr(cli, "find_dotenv", lambda usecwd: "discovered.env")
    monkeypatch.setattr(cli, "load_dotenv", lambda path: None)
    monkeypatch.setattr(
        cli.doctor_command,
        "run",
        lambda args: captured.append(args) or 0,
    )

    assert cli.main(["doctor", ISSUE_URL, "--models", "--debug"]) == 0

    args = captured[0]
    assert (args.url, args.models, args.debug, args.dotenv) == (
        ISSUE_URL,
        True,
        True,
        "discovered.env",
    )


@pytest.mark.parametrize("url", ["design.md", "https://gitlab.com/acme/widgets"])
def test_doctor_rejects_a_malformed_url_before_repository_or_model_work(
    url: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    def unexpected(*args: object, **kwargs: object) -> None:
        raise AssertionError("doctor did work before validating its URL")

    monkeypatch.setattr(cli.doctor_command, "_version", unexpected)
    monkeypatch.setattr(cli.doctor_command, "model_probes", unexpected)
    monkeypatch.setattr(cli.doctor_command, "_repository", unexpected)

    with pytest.raises(SystemExit, match="2"):
        cli.main(["doctor", url, "--models"])

    assert "Not a GitHub repository URL" in capsys.readouterr().err


@pytest.mark.parametrize("flag", ["-v", "--version"])
def test_version_prints_the_version_of_the_installed_package(
    flag: str, capsys: pytest.CaptureFixture[str]
) -> None:
    pyproject = Path(__file__).parents[1] / "pyproject.toml"
    project = tomllib.loads(pyproject.read_text(encoding="utf-8"))["project"]

    with pytest.raises(SystemExit) as raised:
        cli.main([flag])

    assert raised.value.code == 0
    assert capsys.readouterr().out == f"wonka {project['version']}\n"
