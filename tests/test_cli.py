from __future__ import annotations

import tomllib
from pathlib import Path
from typing import Any

import anthropic
import httpx2
import openai
import pytest
from helpers import ISSUE_URL, FakeAgentRuns, printed, steps
from langchain_anthropic.chat_models import AnthropicInvalidRequestError
from langchain_core.exceptions import (
    ModelAPIError,
    ModelAuthenticationError,
    ModelConnectionError,
    ModelError,
    ModelNotFoundError,
    ModelPermissionDeniedError,
    ModelRateLimitError,
    ModelTimeoutError,
)

from wonka import cli, git, models, providers
from wonka.agent import StepLimitError, TimeLimitError
from wonka.cli import COMMANDS, HIDDEN, SHORT_FLAGS
from wonka.doctor import command as doctor_command
from wonka.plan import command as plan_command

PLANNING_STARTED = (
    "Started planning issue #42 'Add a feature' (comments: 2) in workspace"
)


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
    shorts = {command: flag for flag, command in SHORT_FLAGS.items()}
    for command in COMMANDS.keys() - HIDDEN:
        name = f"{command}, {shorts[command]}" if command in shorts else command
        assert any(
            line.startswith(f"  {name}  ") and COMMANDS[command] in line
            for line in out.splitlines()
        ), f"{name} is not listed with a summary"
    # Their output moved to `status <issue-url>` and `status --lessons`.
    assert not any(
        line.split()[:1] in (["log"], ["lessons"]) for line in out.splitlines()
    )
    assert "  -v, --version   version for wonka\n" in out
    assert out.endswith(
        'Use "wonka [command] --help" for more information about a command.\n'
    )


@pytest.mark.parametrize("command", ["db", "clean"])
def test_help_leaves_out_a_hidden_command_which_still_shows_its_help(
    command: str, capsys: pytest.CaptureFixture[str]
) -> None:
    with pytest.raises(SystemExit, match="0"):
        cli.main(["--help"])
    listed = [
        line.split()[0]
        for line in capsys.readouterr().out.splitlines()
        if line.startswith("  ")
    ]
    assert command not in listed

    with pytest.raises(SystemExit, match="0"):
        cli.main([command, "--help"])

    assert capsys.readouterr().out.startswith(f"usage: wonka {command}")


def test_clean_still_runs_though_help_leaves_it_out() -> None:
    assert cli.main(["clean"]) == 0


@pytest.mark.parametrize(
    ("flag", "arguments"),
    [
        ("-p", [ISSUE_URL, "--edit"]),
        ("-a", [ISSUE_URL, "--debug"]),
        ("-w", ["--workers", "3", "acme/widgets"]),
        ("-s", ["--all", "--json"]),
        ("-d", [ISSUE_URL, "--models"]),
        ("-u", ["--by", "model", "--days", "2"]),
    ],
)
def test_a_short_flag_runs_its_command_with_the_arguments_after_it(
    flag: str, arguments: list[str]
) -> None:
    parser = cli._parser("")

    short = cli._parse(parser, [flag, *arguments])

    assert short == cli._parse(parser, [SHORT_FLAGS[flag], *arguments])
    assert short.command == SHORT_FLAGS[flag]


def test_every_short_flag_is_covered() -> None:
    assert set(SHORT_FLAGS) == {"-p", "-a", "-w", "-s", "-d", "-u"}
    assert not set(SHORT_FLAGS.values()) & {"setup", "serve", "clean", "sandbox"}


def test_a_short_flag_prints_what_its_command_prints(
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert cli.main(["status", "--json"]) == 0
    long = capsys.readouterr().out

    assert cli.main(["-s", "--json"]) == 0

    assert capsys.readouterr().out == long


@pytest.mark.parametrize(
    ("arguments", "named"),
    [
        (["-p", "plan", ISSUE_URL], ("-p", "plan")),
        (["-p", "-a", ISSUE_URL], ("-p", "-a")),
        (["-s", "db"], ("-s", "db")),
    ],
)
def test_a_short_flag_with_a_command_or_another_short_flag_names_both(
    arguments: list[str], named: tuple[str, str], capsys: pytest.CaptureFixture[str]
) -> None:
    with pytest.raises(SystemExit) as stopped:
        cli.main(arguments)

    assert stopped.value.code != 0
    err = capsys.readouterr().err
    assert all(name in err for name in named), err


def test_a_short_flag_that_is_not_first_is_refused(
    capsys: pytest.CaptureFixture[str],
) -> None:
    with pytest.raises(SystemExit, match="2"):
        cli.main(["-pa", ISSUE_URL])

    assert "-p stands for `plan` and comes first" in capsys.readouterr().err


def test_command_help_keeps_its_own_usage(
    capsys: pytest.CaptureFixture[str],
) -> None:
    with pytest.raises(SystemExit, match="0"):
        cli.main(["plan", "--help"])

    assert capsys.readouterr().out.startswith("usage: wonka plan")


def test_work_help_lists_workers(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit, match="0"):
        cli.main(["work", "--help"])

    out = capsys.readouterr().out
    assert "--workers N" in out
    assert "issues `work` takes the next action on at once" in out
    assert "--yolo" in out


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


def _response(status: int) -> httpx2.Response:
    request = httpx2.Request("POST", "https://api.example.com/v1/messages")
    return httpx2.Response(status, request=request)


def _out_of_quota() -> ModelRateLimitError:
    error = ModelRateLimitError("rate limited")
    error.code = "insufficient_quota"  # type: ignore[attr-defined]
    return error


_OUT_OF_CREDIT = (
    "The model provider account is out of credit. Top up its balance or switch "
    "to another model in the config file."
)
_UNAVAILABLE = "Run the command again; `apply` continues from where it stopped."
_BAD_KEY = (
    "The model provider rejected the API key. Check the key of the configured "
    "model in .env."
)


# One case per `except` branch `main` had before model errors were translated
# in `wonka.model_errors`, and per condition within one.
@pytest.mark.parametrize(
    ("error", "message"),
    [
        (
            ModelNotFoundError("not found"),
            "A model is unavailable: not found. Set WONKA_MODEL or the models of "
            "the config file to models available to the provider accounts.",
        ),
        (
            ModelRateLimitError("rate limited"),
            "Model provider rejected the request. Check rate limits, available "
            "credits, billing settings, and model configuration. Purchase credits "
            "if needed.",
        ),
        (_out_of_quota(), _OUT_OF_CREDIT),
        (
            AnthropicInvalidRequestError(
                "Your credit balance is too low.", response=_response(400), body=None
            ),
            "Anthropic credit balance is too low. Purchase credits or upgrade "
            "your Anthropic plan.",
        ),
        (
            AnthropicInvalidRequestError(
                "unsupported parameter", response=_response(400), body=None
            ),
            "Anthropic rejected the request: unsupported parameter",
        ),
        (ModelAuthenticationError("bad key"), _BAD_KEY),
        (ModelPermissionDeniedError("denied"), _BAD_KEY),
        (
            ModelTimeoutError("timed out"),
            "The model did not answer within its time limit. Run the command "
            "again, or raise timeout_seconds in the config file if it keeps "
            "happening.",
        ),
        (
            ModelConnectionError("no route"),
            f"The model provider is unavailable: no route. {_UNAVAILABLE}",
        ),
        (
            ModelAPIError("overloaded"),
            f"The model provider is unavailable: overloaded. {_UNAVAILABLE}",
        ),
        (ModelError("odd"), "The model request failed: odd"),
        (
            anthropic.APIStatusError("teapot", response=_response(402), body=None),
            _OUT_OF_CREDIT,
        ),
        (
            openai.APIStatusError("teapot", response=_response(402), body=None),
            _OUT_OF_CREDIT,
        ),
        (
            anthropic.APIStatusError("a teapot", response=_response(418), body=None),
            "The model provider rejected the request: a teapot",
        ),
        (
            openai.APIStatusError("a teapot", response=_response(418), body=None),
            "The model provider rejected the request: a teapot",
        ),
        (
            TimeLimitError("out of time"),
            "The agent ran out of time before finishing. Run the command again, "
            "or raise agent_timeout_seconds in [apply] of the config file to "
            "allow more.",
        ),
        (
            StepLimitError("out of steps"),
            "The agent used all of its steps before finishing. Raise its role's "
            "limit in [max_agent_steps] in the config file to allow more.",
        ),
    ],
)
def test_cli_says_what_to_do_about_a_model_or_agent_failure(
    planned_issue: str,
    agent_runs: FakeAgentRuns,
    capsys: pytest.CaptureFixture[str],
    error: Exception,
    message: str,
) -> None:
    agent_runs.error = error

    with pytest.raises(SystemExit) as raised:
        cli.main(["plan", planned_issue])

    assert raised.value.code == 2
    assert capsys.readouterr().err == f"wonka: error: {message}\n"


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

    assert "Not an issue on https://github.com: design.md." in capsys.readouterr().err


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
        providers.ModelSettings(
            providers.builtin_providers()["openai"], "gpt-5.6-Terra", "medium", 120, 40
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


def test_commands_log_only_their_steps_without_debug(
    planned_issue: str, capsys: pytest.CaptureFixture[str]
) -> None:
    assert cli.main(["plan", planned_issue]) == 0

    output = capsys.readouterr()
    assert output.err == ""
    assert "# Generated plan" in printed(output.out)
    logged = steps(output.out)
    assert logged[0].startswith(PLANNING_STARTED)
    assert logged[1:] == ["Started the planning agent with a limit of 40 steps"]


def test_debug_logs_every_detail(
    planned_issue: str, capsys: pytest.CaptureFixture[str]
) -> None:
    assert cli.main(["plan", planned_issue, "--debug"]) == 0

    output = capsys.readouterr()
    assert "# Generated plan" in printed(output.out)
    logged = steps(output.out)
    assert logged[0].startswith(PLANNING_STARTED)
    assert any(step.startswith("$ git ") and " clone " in step for step in logged)
    assert "Started the planning agent with a limit of 40 steps" in logged
    assert any(
        step.startswith("plan: saved ") and step.endswith(" characters")
        for step in logged
    )


def test_doctor_wires_url_models_debug_and_the_discovered_dotenv(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured: list[Any] = []
    monkeypatch.setattr(cli, "find_dotenv", lambda usecwd: "discovered.env")
    monkeypatch.setattr(cli, "load_dotenv", lambda path: None)
    monkeypatch.setattr(
        doctor_command,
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

    monkeypatch.setattr(doctor_command, "_version", unexpected)
    monkeypatch.setattr(doctor_command, "model_probes", unexpected)
    monkeypatch.setattr(doctor_command, "check_repository", unexpected)

    with pytest.raises(SystemExit, match="2"):
        cli.main(["doctor", url, "--models"])

    assert (
        f"Not an issue or a repository on https://github.com: {url}. Expected "
        "<owner>/<repository>#<number>, <owner>/<repository>, or the URL of either."
    ) in capsys.readouterr().err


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
