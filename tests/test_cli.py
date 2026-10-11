from __future__ import annotations

import json
from contextlib import contextmanager
from pathlib import Path
from subprocess import CompletedProcess

import pytest
from langchain.agents.middleware.model_call_limit import ModelCallLimitExceededError
from langchain_core.exceptions import ModelNotFoundError, ModelRateLimitError

from wonka import agent, cli, models
from wonka.tools import _pytest_command, repository_tools


class FakeResponse:
    content = "# Generated plan\n"


class FakeModel:
    def invoke(self, messages: object) -> FakeResponse:
        return FakeResponse()


class FakeAnthropicInvalidRequestError(Exception):
    """Test double for the exception exposed by langchain-anthropic."""


@pytest.fixture(autouse=True)
def api_key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")


def test_cli_reports_missing_api_key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("OPENAI_API_KEY")

    with pytest.raises(SystemExit, match="2"):
        cli.main(["plan", "design.md"])


def test_cli_reports_unavailable_model(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    design = tmp_path / "design.md"
    design.write_text("Design", encoding="utf-8")
    monkeypatch.setattr(
        cli.ModelFactory,
        "create",
        lambda *args: (_ for _ in ()).throw(ModelNotFoundError("not found")),
    )

    with pytest.raises(SystemExit, match="2"):
        cli.main(["plan", str(design), "--repository", str(tmp_path)])

    assert "WONKA_MODEL" in capsys.readouterr().err


def test_cli_reports_rate_limit(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    design = tmp_path / "design.md"
    design.write_text("Design", encoding="utf-8")
    monkeypatch.setattr(
        cli.ModelFactory,
        "create",
        lambda *args: (_ for _ in ()).throw(ModelRateLimitError("rate limited")),
    )

    with pytest.raises(SystemExit, match="2"):
        cli.main(["plan", str(design), "--repository", str(tmp_path)])

    assert "billing settings" in capsys.readouterr().err


def test_cli_reports_anthropic_insufficient_credit(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    design = tmp_path / "design.md"
    design.write_text("Design", encoding="utf-8")

    class InsufficientCreditModel:
        def invoke(self, messages: object) -> FakeResponse:
            raise FakeAnthropicInvalidRequestError(
                "Your credit balance is too low to access the Anthropic API."
            )

    monkeypatch.setenv("WONKA_MODEL", "claude-sonnet-4-5")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
    monkeypatch.setattr(
        cli, "AnthropicInvalidRequestError", FakeAnthropicInvalidRequestError
    )
    monkeypatch.setattr(
        cli.ModelFactory, "create", lambda *args: InsufficientCreditModel()
    )

    with pytest.raises(SystemExit, match="2"):
        cli.main(["plan", str(design), "--repository", str(tmp_path)])

    assert "Purchase credits" in capsys.readouterr().err


def test_plan_persists_raw_response_and_repository(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    repository = tmp_path / "repository"
    repository.mkdir()
    (repository / "app.py").write_text("answer = 42\n", encoding="utf-8")
    design = tmp_path / "design.md"
    design.write_text("Add a feature", encoding="utf-8")
    monkeypatch.setattr(cli.ModelFactory, "create", lambda *args: FakeModel())

    assert cli.main(["plan", str(design), "--repository", str(repository)]) == 0

    artifact = Path(capsys.readouterr().out.strip())
    assert artifact.read_text(encoding="utf-8") == "# Generated plan\n"
    assert (artifact.parent / "repository.txt").read_text(encoding="utf-8") == str(
        repository.resolve()
    )


def test_response_text_joins_responses_api_text_blocks() -> None:
    assert cli._response_text(
        [{"type": "output_text", "text": "# Plan"}, {"type": "text", "text": "\n"}]
    ) == "# Plan\n"


def test_factory_creates_openai_model(monkeypatch: pytest.MonkeyPatch) -> None:
    captured: dict[str, object] = {}

    def fake_chat_openai(**kwargs: object) -> object:
        captured.update(kwargs)
        return object()

    monkeypatch.setattr(models, "ChatOpenAI", fake_chat_openai)

    models.ModelFactory.create("test-model", "medium", 120)

    assert captured["use_responses_api"] is True


def test_factory_creates_anthropic_model(monkeypatch: pytest.MonkeyPatch) -> None:
    captured: dict[str, object] = {}

    def fake_chat_anthropic(**kwargs: object) -> object:
        captured.update(kwargs)
        return object()

    monkeypatch.setattr(models, "ChatAnthropic", fake_chat_anthropic)

    models.ModelFactory.create("claude-sonnet-4-5", "medium", 120)

    assert captured == {
        "model": "claude-sonnet-4-5",
        "reasoning_effort": "medium",
        "timeout": 120,
        "max_retries": 0,
    }


def test_factory_owns_provider_credential_requirements() -> None:
    assert models.ModelFactory.required_api_key("claude-sonnet-4-5") == (
        "ANTHROPIC_API_KEY"
    )
    assert models.ModelFactory.required_api_key("gpt-5.6-Terra") == "OPENAI_API_KEY"


def test_cli_requires_anthropic_key_for_claude(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("WONKA_MODEL", "claude-sonnet-4-5")
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.setattr(cli, "load_dotenv", lambda: None)

    with pytest.raises(SystemExit, match="2"):
        cli.main(["plan", "design.md"])

    assert "ANTHROPIC_API_KEY" in capsys.readouterr().err


def test_implementation_limits_model_calls_not_tool_calls(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    captured: dict[str, object] = {}

    class FakeAgent:
        def invoke(self, request: object, config: object) -> None:
            captured["request"] = request
            captured["config"] = config

    def fake_create_agent(**kwargs: object) -> FakeAgent:
        captured.update(kwargs)
        return FakeAgent()

    monkeypatch.setattr(agent, "create_agent", fake_create_agent)
    monkeypatch.setattr(
        agent,
        "run_pytest",
        lambda repository, command_timeout: CompletedProcess([], 0, "", ""),
    )

    agent.run_implementation(
        model=object(),
        system_prompt="Implement the plan.",
        plan="Add a test.",
        usage_path=tmp_path / "usage.json",
        repository=tmp_path,
        command_timeout=300,
        max_iterations=5,
    )

    middleware = captured["middleware"]
    assert len(middleware) == 1
    assert middleware[0].run_limit == 5
    assert captured["config"] == {"recursion_limit": 20}


def test_implementation_overwrites_usage_for_the_plan(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    usage_path = tmp_path / "usage.json"
    usage_path.write_text('{"models": {"old": {}}}\n', encoding="utf-8")

    class FakeAgent:
        def invoke(self, request: object, config: object) -> None:
            return None

    @contextmanager
    def fake_usage_callback() -> object:
        yield type(
            "Usage",
            (),
            {
                "usage_metadata": {
                    "test-model": {
                        "input_tokens": 10,
                        "output_tokens": 20,
                        "total_tokens": 30,
                    }
                }
            },
        )()

    monkeypatch.setattr(agent, "create_agent", lambda **kwargs: FakeAgent())
    monkeypatch.setattr(agent, "get_usage_metadata_callback", fake_usage_callback)
    monkeypatch.setattr(
        agent,
        "run_pytest",
        lambda repository, command_timeout: CompletedProcess([], 0, "", ""),
    )

    agent.run_implementation(
        model=object(),
        system_prompt="Implement the plan.",
        plan="Add a test.",
        usage_path=usage_path,
        repository=tmp_path,
        command_timeout=300,
        max_iterations=5,
    )

    assert json.loads(usage_path.read_text(encoding="utf-8")) == {
        "models": {
            "test-model": {
                "input_tokens": 10,
                "output_tokens": 20,
                "total_tokens": 30,
            }
        }
    }


def test_implement_uses_companion_repository(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repository = tmp_path / "repository"
    repository.mkdir()
    artifact = tmp_path / "artifact"
    artifact.mkdir()
    plan = artifact / "plan.md"
    plan.write_text("Implement it", encoding="utf-8")
    (artifact / "repository.txt").write_text(str(repository), encoding="utf-8")
    captured: dict[str, object] = {}
    monkeypatch.setattr(cli.ModelFactory, "create", lambda *args: FakeModel())
    monkeypatch.setattr(
        cli,
        "run_implementation",
        lambda **kwargs: (
            captured.update(kwargs),
            CompletedProcess([], 0, "", ""),
        )[1],
    )

    assert cli.main(["implement", str(plan)]) == 0
    assert captured["repository"] == repository.resolve()
    assert captured["plan"] == "Implement it"
    assert captured["usage_path"] == artifact / "usage.json"


def test_implement_returns_test_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    repository = tmp_path / "repository"
    repository.mkdir()
    plan = tmp_path / "plan.md"
    plan.write_text("Implement it", encoding="utf-8")
    monkeypatch.setattr(cli.ModelFactory, "create", lambda *args: FakeModel())
    monkeypatch.setattr(
        cli,
        "run_implementation",
        lambda **kwargs: CompletedProcess([], 1, "failed test\n", ""),
    )

    assert cli.main(["implement", str(plan), "--repository", str(repository)]) == 1
    assert "failed test" in capsys.readouterr().err


def test_implement_reports_model_decision_limit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    repository = tmp_path / "repository"
    repository.mkdir()
    plan = tmp_path / "plan.md"
    plan.write_text("Implement it", encoding="utf-8")
    monkeypatch.setattr(cli.ModelFactory, "create", lambda *args: FakeModel())
    monkeypatch.setattr(
        cli,
        "run_implementation",
        lambda **kwargs: (_ for _ in ()).throw(
            ModelCallLimitExceededError(0, 5, None, 5)
        ),
    )

    with pytest.raises(SystemExit, match="2"):
        cli.main(["implement", str(plan), "--repository", str(repository)])

    assert "Partial changes were kept" in capsys.readouterr().err


def test_repository_tools_reject_paths_outside_repository(tmp_path: Path) -> None:
    tools = {item.name: item for item in repository_tools(tmp_path, 10)}

    with pytest.raises(ValueError, match="within the repository"):
        tools["read_file"].invoke({"path": "../secret.txt"})


def test_repository_tools_write_and_run_pytest(tmp_path: Path) -> None:
    tools = {item.name: item for item in repository_tools(tmp_path, 10)}
    tools["write_file"].invoke(
        {"path": "test_sample.py", "content": "def test_ok():\n    assert True\n"}
    )

    output = tools["run_command"].invoke({"command": "pytest -q"})

    assert "exit code: 0" in output


def test_repository_tools_reject_non_pytest_command(tmp_path: Path) -> None:
    tools = {item.name: item for item in repository_tools(tmp_path, 10)}

    with pytest.raises(ValueError, match="Only pytest"):
        tools["run_command"].invoke({"command": "git status"})


def test_pytest_command_prefers_target_virtual_environment(tmp_path: Path) -> None:
    target_python = tmp_path / ".venv" / "bin" / "python"
    target_python.parent.mkdir(parents=True)
    target_python.touch()

    assert _pytest_command("pytest -q", tmp_path) == [
        str(target_python),
        "-m",
        "pytest",
        "-q",
    ]
