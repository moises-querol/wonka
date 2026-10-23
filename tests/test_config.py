from __future__ import annotations

import os
from pathlib import Path

import pytest
from helpers import ISSUE_URL

from wonka import cli, settings
from wonka.config import ROLES, ConfigError
from wonka.models import ModelSettings, Provider

PROVIDERS_EXAMPLE = """
[providers.openrouter]
api = "openai-chat"
base_url = "https://openrouter.ai/api/v1"
api_key_env = "OPENROUTER_API_KEY"

[providers.gpu-box]
api = "openai-chat"
base_url = "http://gpu-box:8000/v1"

[models.coder]
provider = "anthropic"
model = "claude-opus-5-5"
reasoning_effort = "high"

[models.local]
provider = "gpu-box"
model = "qwen3-coder"
reasoning_effort = false
timeout_seconds = 600

[default]
model = "coder"
"""

ROLES_EXAMPLE = """
[models.coder]
provider = "anthropic"
model = "claude-opus-5-5"
reasoning_effort = "medium"

[models.local]
provider = "ollama"
model = "qwen3-coder"
timeout_seconds = 600

[models.cheap]
provider = "anthropic"
model = "claude-haiku-5-5"

[default]
model = "coder"

[roles.plan]
reasoning_effort = "high"

[roles.review]
model = "local"
max_agent_steps = 60

[roles.triage]
model = "cheap"

[roles.reply]
model = "openai:gpt-5.6-Terra"
"""

ANTHROPIC = Provider("anthropic", "anthropic", api_key_env="ANTHROPIC_API_KEY")
OPENAI = Provider("openai", "openai-responses", api_key_env="OPENAI_API_KEY")
OLLAMA = Provider("ollama", "openai-chat", base_url="http://localhost:11434/v1")
GPU_BOX = Provider("gpu-box", "openai-chat", base_url="http://gpu-box:8000/v1")


@pytest.fixture
def config_file() -> Path:
    return Path(os.environ["WONKA_CONFIG"])


def resolve(role: str = "plan") -> ModelSettings:
    return settings.model_settings([role])[role]


def test_default_model_of_the_file_is_used(config_file: Path) -> None:
    config_file.write_text(PROVIDERS_EXAMPLE, encoding="utf-8")

    assert resolve() == ModelSettings(ANTHROPIC, "claude-opus-5-5", "high", 120, 20)


def test_a_named_model_brings_its_provider_and_settings(
    config_file: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config_file.write_text(PROVIDERS_EXAMPLE, encoding="utf-8")
    monkeypatch.setenv("WONKA_MODEL", "local")

    assert resolve() == ModelSettings(GPU_BOX, "qwen3-coder", None, 600, 20)


def test_provider_prefix_selects_any_provider(
    config_file: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config_file.write_text(PROVIDERS_EXAMPLE, encoding="utf-8")
    monkeypatch.setenv("WONKA_MODEL", "openrouter:meta-llama/llama-3.3-70b-instruct")

    found = resolve()

    assert found.model == "meta-llama/llama-3.3-70b-instruct"
    assert found.provider == Provider(
        "openrouter",
        "openai-chat",
        "https://openrouter.ai/api/v1",
        "OPENROUTER_API_KEY",
    )


def test_a_prefix_that_is_no_provider_is_guessed_as_before(
    config_file: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config_file.write_text(PROVIDERS_EXAMPLE, encoding="utf-8")
    monkeypatch.setenv("WONKA_MODEL", "ft:gpt-4o:acme::abc")

    assert (resolve().provider, resolve().model) == (OPENAI, "ft:gpt-4o:acme::abc")


def test_review_model_accepts_the_same_forms_and_falls_back(
    config_file: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config_file.write_text(PROVIDERS_EXAMPLE, encoding="utf-8")

    assert resolve("review").model == "claude-opus-5-5"
    monkeypatch.setenv("WONKA_REVIEW_MODEL", "local")
    assert resolve("review").provider == GPU_BOX
    monkeypatch.setenv("WONKA_REVIEW_MODEL", "openrouter:some/model")
    assert resolve("review").provider.name == "openrouter"
    assert resolve("plan").model == "claude-opus-5-5"


def test_a_provider_in_the_file_replaces_the_builtin_one(
    config_file: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config_file.write_text(
        '[providers.anthropic]\napi = "anthropic"\n'
        'base_url = "https://proxy.example/"\napi_key_env = "PROXY_TOKEN"\n',
        encoding="utf-8",
    )
    monkeypatch.setenv("WONKA_MODEL", "claude-sonnet-4-5")

    assert resolve().provider == Provider(
        "anthropic", "anthropic", "https://proxy.example/", "PROXY_TOKEN"
    )


def test_a_named_model_without_settings_uses_the_environment(
    config_file: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config_file.write_text(
        '[models.plain]\nprovider = "openai"\nmodel = "gpt-5"\n', encoding="utf-8"
    )
    monkeypatch.setenv("WONKA_MODEL", "plain")
    monkeypatch.setenv("WONKA_REASONING_EFFORT", "low")
    monkeypatch.setenv("WONKA_MODEL_TIMEOUT_SECONDS", "300")
    monkeypatch.setenv("WONKA_MAX_AGENT_STEPS", "40")

    assert resolve() == ModelSettings(OPENAI, "gpt-5", "low", 300, 40)


def test_roles_use_their_configured_models(config_file: Path) -> None:
    config_file.write_text(ROLES_EXAMPLE, encoding="utf-8")

    found = settings.model_settings()

    coder = ModelSettings(ANTHROPIC, "claude-opus-5-5", "medium", 120, 20)
    assert found == {
        "plan": ModelSettings(ANTHROPIC, "claude-opus-5-5", "high", 120, 20),
        "implement": coder,
        "review": ModelSettings(OLLAMA, "qwen3-coder", "medium", 600, 60),
        "refactor": coder,
        "rebase": coder,
        "triage": ModelSettings(ANTHROPIC, "claude-haiku-5-5", "medium", 120, 20),
        "pull_request": coder,
        "commit": coder,
        "reply": ModelSettings(OPENAI, "gpt-5.6-Terra", "medium", 120, 20),
        "lessons": coder,
    }


def test_settings_come_from_role_then_model_then_environment(
    config_file: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config_file.write_text(
        '[models.slow]\nprovider = "ollama"\nmodel = "big"\n'
        'max_agent_steps = 50\ntimeout_seconds = 500\nreasoning_effort = "low"\n'
        '[default]\nmodel = "slow"\n'
        "[roles.implement]\nmax_agent_steps = 80\ntimeout_seconds = 900\n"
        "reasoning_effort = false\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("WONKA_MAX_AGENT_STEPS", "30")
    monkeypatch.setenv("WONKA_MODEL_TIMEOUT_SECONDS", "100")
    monkeypatch.setenv("WONKA_REASONING_EFFORT", "high")

    implement, plan = resolve("implement"), resolve("plan")
    assert (implement.max_agent_steps, implement.timeout) == (80, 900)
    assert implement.reasoning_effort is None
    assert (plan.max_agent_steps, plan.timeout, plan.reasoning_effort) == (
        50,
        500,
        "low",
    )
    monkeypatch.setenv("WONKA_MODEL", "ollama:other")
    assert (resolve("plan").max_agent_steps, resolve("plan").timeout) == (30, 100)


def test_wonka_model_replaces_only_roles_without_their_own_model(
    config_file: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config_file.write_text(ROLES_EXAMPLE, encoding="utf-8")
    monkeypatch.setenv("WONKA_MODEL", "ollama:qwen3:8b")

    found = settings.model_settings()

    assert {role: found[role].label for role in ROLES} == {
        "plan": "ollama:qwen3:8b",
        "implement": "ollama:qwen3:8b",
        "review": "ollama:qwen3-coder",
        "refactor": "ollama:qwen3:8b",
        "rebase": "ollama:qwen3:8b",
        "triage": "anthropic:claude-haiku-5-5",
        "pull_request": "ollama:qwen3:8b",
        "commit": "ollama:qwen3:8b",
        "reply": "openai:gpt-5.6-Terra",
        "lessons": "ollama:qwen3:8b",
    }


def test_wonka_review_model_replaces_a_configured_review_role(
    config_file: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config_file.write_text(ROLES_EXAMPLE, encoding="utf-8")
    monkeypatch.setenv("WONKA_REVIEW_MODEL", "claude-sonnet-4-5")

    review = resolve("review")

    assert review.label == "anthropic:claude-sonnet-4-5"
    assert review.max_agent_steps == 60


def test_the_default_config_file_may_be_missing(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.delenv("WONKA_CONFIG")
    monkeypatch.setenv("HOME", str(tmp_path / "home"))

    assert resolve().label == "openai:gpt-5.6-Terra"


def test_the_default_config_file_is_read_from_home(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.delenv("WONKA_CONFIG")
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    path = tmp_path / "home" / ".wonka" / "config.toml"
    path.parent.mkdir(parents=True)
    path.write_text(PROVIDERS_EXAMPLE, encoding="utf-8")

    assert resolve().label == "anthropic:claude-opus-5-5"


def test_a_missing_wonka_config_file_is_an_error(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("WONKA_CONFIG", str(tmp_path / "missing.toml"))

    with pytest.raises(ConfigError, match=r"missing\.toml does not exist"):
        resolve()


@pytest.mark.parametrize(
    ("text", "problem"),
    [
        ("[models\n", "invalid TOML"),
        ("[other]\n", "unknown field(s): other"),
        ('[default]\nmodel = "gpt-5"\nextra = 1\n', "unknown field(s): extra"),
        (
            '[providers.x]\napi = "anthropic"\napi_key = "sk-1"\n',
            "keys never go in the file",
        ),
        ('[providers.x]\napi = "grpc"\n', "unknown api 'grpc'"),
        ('[providers.x]\napi = "openai-chat"\n', "needs a `base_url`"),
        (
            '[providers.x]\napi = "anthropic"\napi_key_env = "MY_CREDENTIAL"\n',
            "must end in _KEY, _TOKEN, or _SECRET",
        ),
        ('[models.m]\nmodel = "gpt-5"\n', "needs `provider`"),
        ('[models.m]\nprovider = "openai"\n', "needs `model`"),
        (
            '[models.m]\nprovider = "nowhere"\nmodel = "x"\n',
            "unknown provider 'nowhere'",
        ),
        ('[models."a:b"]\nprovider = "openai"\nmodel = "x"\n', "may not contain ':'"),
        ('[default]\nmodel = "gpt-5"\n', "names model 'gpt-5'"),
        ('[default]\nmodel = "nowhere:gpt-5"\n', "names model 'nowhere:gpt-5'"),
        ("[roles.planning]\n", "Unknown role [roles.planning]"),
        ("[roles.plan]\ntemperature = 1\n", "unknown field(s): temperature"),
        ('[roles.plan]\nmodel = "ghost"\n', "names model 'ghost'"),
        ("[roles.triage]\nmax_agent_steps = 5\n", "takes no max_agent_steps"),
        ("[roles.pull_request]\nmax_agent_steps = 5\n", "takes no max_agent_steps"),
        ("[roles.reply]\nmax_agent_steps = 5\n", "takes no max_agent_steps"),
        ("[roles.plan]\nmax_agent_steps = 0\n", "positive integer"),
        ("[roles.plan]\nreasoning_effort = true\n", "reasoning_effort"),
    ],
)
def test_a_broken_config_file_stops_the_cli_before_any_work(
    config_file: Path,
    text: str,
    problem: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    config_file.write_text(text, encoding="utf-8")

    def no_github(account: object) -> None:
        raise AssertionError("GitHub was called")

    monkeypatch.setattr(cli.plan_command, "GitHub", no_github)

    with pytest.raises(SystemExit, match="2"):
        cli.main(["plan", ISSUE_URL])

    error = " ".join(capsys.readouterr().err.split())
    assert str(config_file) in error
    assert problem in error


@pytest.mark.parametrize("value", ["", None])
def test_a_missing_key_of_a_configured_provider_stops_every_command(
    config_file: Path,
    value: str | None,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    config_file.write_text(PROVIDERS_EXAMPLE, encoding="utf-8")
    monkeypatch.setenv("WONKA_MODEL", "openrouter:some/model")
    if value is None:
        monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    else:
        monkeypatch.setenv("OPENROUTER_API_KEY", value)

    for arguments in (["plan", ISSUE_URL], ["implement", "plan.md"], ["work", "a/b"]):
        with pytest.raises(SystemExit, match="2"):
            cli.main(arguments)
        assert "OPENROUTER_API_KEY is required" in capsys.readouterr().err


def test_plan_checks_only_the_key_of_the_plan_role(
    config_file: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    config_file.write_text(ROLES_EXAMPLE, encoding="utf-8")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "anthropic-key")
    monkeypatch.delenv("OPENAI_API_KEY")

    with pytest.raises(SystemExit, match="2"):
        cli.main(["implement", "plan.md"])
    assert "OPENAI_API_KEY is required" in capsys.readouterr().err

    with pytest.raises(SystemExit, match="2"):
        cli.main(["plan", "not-a-url"])
    assert "Not a GitHub issue URL" in capsys.readouterr().err
