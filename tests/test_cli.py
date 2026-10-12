from __future__ import annotations

import json
from contextlib import contextmanager
from pathlib import Path
from subprocess import CompletedProcess

import pytest
from langchain.agents.middleware.model_call_limit import ModelCallLimitExceededError
from langchain_core.exceptions import ModelNotFoundError, ModelRateLimitError
from langchain_core.messages import AIMessage, HumanMessage

from wonka import agent, cli, models, tools
from wonka.tools import _pytest_command, repository_context, repository_tools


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
    assert (
        cli._response_text(
            [{"type": "output_text", "text": "# Plan"}, {"type": "text", "text": "\n"}]
        )
        == "# Plan\n"
    )


def test_prompts_keep_required_guidance() -> None:
    plan = cli._prompt("plan.md")
    implement = cli._prompt("implement.md")

    assert "untrusted" in plan
    assert "## Steps" in plan
    assert "untrusted" in implement
    for tool in ("list_files", "read_file", "write_file", "run_command"):
        assert tool in implement


def test_factory_creates_openai_model(monkeypatch: pytest.MonkeyPatch) -> None:
    captured: dict[str, object] = {}

    def fake_chat_openai(**kwargs: object) -> object:
        captured.update(kwargs)
        return object()

    monkeypatch.setattr(models, "ChatOpenAI", fake_chat_openai)

    models.ModelFactory.create("test-model", "medium", 120)

    assert captured["use_responses_api"] is True


def test_factory_creates_mimo_model(monkeypatch: pytest.MonkeyPatch) -> None:
    captured: dict[str, object] = {}

    def fake_chat_openai(**kwargs: object) -> object:
        captured.update(kwargs)
        return object()

    monkeypatch.setenv("MIMO_API_KEY", "mimo-test-key")
    monkeypatch.setattr(models, "ChatOpenAI", fake_chat_openai)

    models.ModelFactory.create("mimo-v2.6-pro", "medium", 120)

    assert captured == {
        "model": "mimo-v2.6-pro",
        "api_key": "mimo-test-key",
        "base_url": "https://api.xiaomimimo.com/v1",
        "reasoning_effort": "medium",
        "timeout": 120,
        "max_retries": 0,
        "use_responses_api": True,
    }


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


def test_factory_creates_ollama_model(monkeypatch: pytest.MonkeyPatch) -> None:
    captured: dict[str, object] = {}

    def fake_chat_openai(**kwargs: object) -> object:
        captured.update(kwargs)
        return object()

    monkeypatch.delenv("OLLAMA_BASE_URL", raising=False)
    monkeypatch.setattr(models, "ChatOpenAI", fake_chat_openai)

    models.ModelFactory.create("ollama:qwen3:8b", "medium", 120)

    assert captured == {
        "model": "qwen3:8b",
        "api_key": "ollama",
        "base_url": "http://localhost:11434/v1",
        "reasoning_effort": "medium",
        "timeout": 120,
        "max_retries": 0,
        "use_responses_api": False,
    }


def test_factory_honours_ollama_base_url(monkeypatch: pytest.MonkeyPatch) -> None:
    captured: dict[str, object] = {}

    def fake_chat_openai(**kwargs: object) -> object:
        captured.update(kwargs)
        return object()

    monkeypatch.setenv("OLLAMA_BASE_URL", "http://gpu-box:11434/v1")
    monkeypatch.setattr(models, "ChatOpenAI", fake_chat_openai)

    models.ModelFactory.create("ollama:llama3.1", "medium", 120)

    assert captured["base_url"] == "http://gpu-box:11434/v1"


def test_ollama_requires_no_api_key(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    design = tmp_path / "design.md"
    design.write_text("Design", encoding="utf-8")
    monkeypatch.setenv("WONKA_MODEL", "ollama:qwen3")
    monkeypatch.delenv("OPENAI_API_KEY")
    monkeypatch.setattr(cli, "load_dotenv", lambda *args: None)
    monkeypatch.setattr(cli.ModelFactory, "create", lambda *args: FakeModel())

    assert models.ModelFactory.required_api_key("ollama:qwen3") is None
    assert cli.main(["plan", str(design), "--repository", str(tmp_path)]) == 0


def test_empty_settings_fall_back_to_defaults(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    design = tmp_path / "design.md"
    design.write_text("Design", encoding="utf-8")
    captured: list[tuple[object, ...]] = []

    def fake_create(*args: object) -> FakeModel:
        captured.append(args)
        return FakeModel()

    monkeypatch.setenv("WONKA_MODEL", "")
    monkeypatch.setenv("WONKA_REASONING_EFFORT", "")
    monkeypatch.setenv("WONKA_MODEL_TIMEOUT_SECONDS", "")
    monkeypatch.setattr(cli, "load_dotenv", lambda *args: None)
    monkeypatch.setattr(cli.ModelFactory, "create", fake_create)

    assert cli.main(["plan", str(design), "--repository", str(tmp_path)]) == 0
    assert captured == [("gpt-5.6-Terra", "medium", 120)]


def test_cli_reports_other_anthropic_invalid_requests(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    design = tmp_path / "design.md"
    design.write_text("Design", encoding="utf-8")

    class BadRequestModel:
        def invoke(self, messages: object) -> FakeResponse:
            raise FakeAnthropicInvalidRequestError("unsupported parameter")

    monkeypatch.setenv("WONKA_MODEL", "claude-sonnet-4-5")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
    monkeypatch.setattr(
        cli, "AnthropicInvalidRequestError", FakeAnthropicInvalidRequestError
    )
    monkeypatch.setattr(cli.ModelFactory, "create", lambda *args: BadRequestModel())

    with pytest.raises(SystemExit, match="2"):
        cli.main(["plan", str(design), "--repository", str(tmp_path)])

    err = capsys.readouterr().err
    assert "unsupported parameter" in err
    assert "credit" not in err


def test_factory_owns_provider_credential_requirements() -> None:
    assert models.ModelFactory.required_api_key("claude-sonnet-4-5") == (
        "ANTHROPIC_API_KEY"
    )
    assert models.ModelFactory.required_api_key("gpt-5.6-Terra") == "OPENAI_API_KEY"
    assert models.ModelFactory.required_api_key("mimo-v2.6-pro") == "MIMO_API_KEY"


def test_cli_requires_anthropic_key_for_claude(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("WONKA_MODEL", "claude-sonnet-4-5")
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.setattr(cli, "load_dotenv", lambda *args: None)

    with pytest.raises(SystemExit, match="2"):
        cli.main(["plan", "design.md"])

    assert "ANTHROPIC_API_KEY" in capsys.readouterr().err


def test_cli_requires_mimo_key_for_mimo(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("WONKA_MODEL", "mimo-v2.6-pro")
    monkeypatch.delenv("MIMO_API_KEY", raising=False)
    monkeypatch.setattr(cli, "load_dotenv", lambda *args: None)

    with pytest.raises(SystemExit, match="2"):
        cli.main(["plan", "design.md"])

    assert "MIMO_API_KEY" in capsys.readouterr().err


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
        report_path=tmp_path / "report.md",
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
        report_path=tmp_path / "report.md",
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
    assert captured["report_path"] == artifact / "report.md"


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


def test_cli_loads_dotenv_from_current_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    design = tmp_path / "design.md"
    design.write_text("Design", encoding="utf-8")
    (tmp_path / ".env").write_text("WONKA_MODEL=ollama:from-dotenv\n", "utf-8")
    captured: list[tuple[object, ...]] = []

    def fake_create(*args: object) -> FakeModel:
        captured.append(args)
        return FakeModel()

    monkeypatch.setenv("WONKA_MODEL", "placeholder")
    monkeypatch.delenv("WONKA_MODEL")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(cli.ModelFactory, "create", fake_create)

    assert cli.main(["plan", str(design), "--repository", str(tmp_path)]) == 0
    assert captured[0][0] == "ollama:from-dotenv"


def test_repository_context_skips_tool_caches(tmp_path: Path) -> None:
    (tmp_path / "app.py").write_text("print('hi')\n", encoding="utf-8")
    for cache in (".pytest_cache", ".ruff_cache"):
        (tmp_path / cache).mkdir()
        (tmp_path / cache / "README.md").write_text("cache noise", encoding="utf-8")

    context = repository_context(tmp_path)

    assert "app.py" in context
    assert "cache noise" not in context


def test_implementation_saves_final_agent_report(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    report_path = tmp_path / "report.md"
    report_path.write_text("stale report", encoding="utf-8")

    class FakeAgent:
        def invoke(self, request: object, config: object) -> dict[str, object]:
            return {
                "messages": [
                    HumanMessage("Implement it"),
                    AIMessage([{"type": "text", "text": "Changed app.py."}]),
                ]
            }

    monkeypatch.setattr(agent, "create_agent", lambda **kwargs: FakeAgent())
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
        report_path=report_path,
        repository=tmp_path,
        command_timeout=300,
        max_iterations=5,
    )

    assert report_path.read_text(encoding="utf-8") == "Changed app.py."


def test_pytest_command_never_runs_uv(tmp_path: Path) -> None:
    command = _pytest_command("uv run pytest tests -q", tmp_path)

    assert command[1:] == ["-m", "pytest", "tests", "-q"]
    assert "uv" not in command


def test_repository_tools_reject_uv_commands_other_than_pytest(
    tmp_path: Path,
) -> None:
    with pytest.raises(ValueError, match="Only pytest"):
        _pytest_command("uv run --with requests pytest", tmp_path)


def test_repository_context_prunes_excluded_folders_and_lock_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "app.py").write_text("APP = 1\n", encoding="utf-8")
    (tmp_path / "uv.lock").write_text("lock noise", encoding="utf-8")
    (tmp_path / ".venv" / "lib").mkdir(parents=True)
    (tmp_path / ".venv" / "lib" / "dep.py").write_text("DEP = 1\n", "utf-8")
    visited: list[str] = []
    real_walk = tools.os.walk

    def recording_walk(root: Path) -> object:
        for current, directories, names in real_walk(root):
            visited.append(Path(current).name)
            yield current, directories, names

    monkeypatch.setattr(tools.os, "walk", recording_walk)

    context = repository_context(tmp_path)

    assert "--- src/app.py ---" in context
    assert "lock noise" not in context
    assert "DEP = 1" not in context
    assert "lib" not in visited


def test_list_files_still_lists_lock_files(tmp_path: Path) -> None:
    (tmp_path / "uv.lock").write_text("lock", encoding="utf-8")
    (tmp_path / "pkg").mkdir()
    (tmp_path / "pkg" / "mod.py").write_text("", encoding="utf-8")
    listing = {item.name: item for item in repository_tools(tmp_path, 10)}[
        "list_files"
    ].invoke({"path": "."})

    assert listing.splitlines() == ["pkg", "pkg/mod.py", "uv.lock"]
