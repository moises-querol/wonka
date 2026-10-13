from __future__ import annotations

from pathlib import Path

import pytest
from conftest import ISSUE_URL, FakeAgentRuns
from langchain.agents.middleware.model_call_limit import ModelCallLimitExceededError
from langchain_core.exceptions import ModelNotFoundError, ModelRateLimitError

from wonka import cli, git, models, settings
from wonka.plan import command as plan_command


class FakeAnthropicInvalidRequestError(Exception):
    """Test double for the exception exposed by langchain-anthropic."""


def test_cli_reports_missing_api_key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("OPENAI_API_KEY")

    with pytest.raises(SystemExit, match="2"):
        cli.main(["plan", ISSUE_URL])


def test_cli_reports_unavailable_model(
    planned_issue: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(
        cli.ModelFactory,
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
        cli.ModelFactory,
        "create",
        lambda *args: (_ for _ in ()).throw(ModelRateLimitError("rate limited")),
    )

    with pytest.raises(SystemExit, match="2"):
        cli.main(["plan", planned_issue])

    assert "billing settings" in capsys.readouterr().err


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

    assert models.ModelFactory.required_api_key("ollama:qwen3") is None
    assert cli.main(["plan", planned_issue]) == 0


def test_empty_settings_fall_back_to_defaults(
    planned_issue: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    captured: list[tuple[object, ...]] = []

    def fake_create(*args: object) -> object:
        captured.append(args)
        return object()

    monkeypatch.setenv("WONKA_MODEL", "")
    monkeypatch.setenv("WONKA_REASONING_EFFORT", "")
    monkeypatch.setenv("WONKA_MODEL_TIMEOUT_SECONDS", "")
    monkeypatch.setattr(cli, "load_dotenv", lambda *args: None)
    monkeypatch.setattr(cli.ModelFactory, "create", fake_create)

    assert cli.main(["plan", planned_issue]) == 0
    assert captured == [("gpt-5.6-Terra", "medium", 120)]


def test_cli_requires_anthropic_key_for_claude(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("WONKA_MODEL", "claude-sonnet-4-5")
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.setattr(cli, "load_dotenv", lambda *args: None)

    with pytest.raises(SystemExit, match="2"):
        cli.main(["plan", ISSUE_URL])

    assert "ANTHROPIC_API_KEY" in capsys.readouterr().err


def test_cli_requires_mimo_key_for_mimo(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("WONKA_MODEL", "mimo-v2.6-pro")
    monkeypatch.delenv("MIMO_API_KEY", raising=False)
    monkeypatch.setattr(cli, "load_dotenv", lambda *args: None)

    with pytest.raises(SystemExit, match="2"):
        cli.main(["plan", ISSUE_URL])

    assert "MIMO_API_KEY" in capsys.readouterr().err


def test_cli_loads_dotenv_from_current_directory(
    planned_issue: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / ".env").write_text("WONKA_MODEL=ollama:from-dotenv\n", "utf-8")
    captured: list[tuple[object, ...]] = []

    def fake_create(*args: object) -> object:
        captured.append(args)
        return object()

    monkeypatch.setenv("WONKA_MODEL", "placeholder")
    monkeypatch.delenv("WONKA_MODEL")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(cli.ModelFactory, "create", fake_create)

    assert cli.main(["plan", planned_issue]) == 0
    assert captured[0][0] == "ollama:from-dotenv"


def test_cli_reports_the_model_decision_limit(
    planned_issue: str,
    agent_runs: FakeAgentRuns,
    capsys: pytest.CaptureFixture[str],
) -> None:
    agent_runs.error = ModelCallLimitExceededError(0, 5, None, 5)

    with pytest.raises(SystemExit, match="2"):
        cli.main(["plan", planned_issue])

    assert "WONKA_MAX_ITERATIONS" in capsys.readouterr().err


def test_implement_requires_the_key_of_the_review_model(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("WONKA_REVIEW_MODEL", "claude-sonnet-4-5")
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.setattr(cli, "load_dotenv", lambda *args: None)

    with pytest.raises(SystemExit, match="2"):
        cli.main(["implement", "plan.md"])

    assert "ANTHROPIC_API_KEY" in capsys.readouterr().err


def test_review_model_defaults_to_the_main_model(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    created: list[object] = []
    monkeypatch.setattr(
        cli.ModelFactory, "create", lambda *args: created.append(args[0])
    )
    monkeypatch.setenv("WONKA_MODEL", "main-model")
    monkeypatch.delenv("WONKA_REVIEW_MODEL", raising=False)

    settings.create_review_model()
    monkeypatch.setenv("WONKA_REVIEW_MODEL", "review-model")
    settings.create_review_model()

    assert created == ["main-model", "review-model"]
