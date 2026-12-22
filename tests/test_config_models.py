from __future__ import annotations

import shutil
import tomllib
from dataclasses import replace
from pathlib import Path

import pytest
from helpers import ISSUE_URL, write_profiles

from wonka import cli, settings
from wonka.apply import command as apply_command
from wonka.config import ROLES
from wonka.config_file import ConfigError, load_config
from wonka.plan import command as plan_command
from wonka.providers import ModelSettings, Provider, builtin_providers
from wonka.work import command as work_command

PROVIDERS_EXAMPLE = """
[providers.gateway]
api = "openai-chat"
base_url = "https://llm.example.com/v1"
api_key_env = "GATEWAY_API_KEY"

[providers.gpu-box]
api = "openai-chat"
base_url = "http://gpu-box:8000/v1"

[roles]
default = "coder"
"""


PROVIDERS_PROFILES = """
[coder]
provider = "anthropic"
model = "claude-opus-5-5"
reasoning_effort = "high"

[local]
provider = "gpu-box"
model = "qwen3-coder"
reasoning_effort = false
timeout_seconds = 600
"""


ROLES_PROFILES = """
[coder]
provider = "anthropic"
model = "claude-opus-5-5"
reasoning_effort = "medium"

[coder-high]
provider = "anthropic"
model = "claude-opus-5-5"
reasoning_effort = "high"

[local]
provider = "ollama"
model = "qwen3-coder"
timeout_seconds = 600

[cheap]
provider = "anthropic"
model = "claude-haiku-5-5"
"""


ROLES_EXAMPLE = """
[roles]
default = "coder"
plan = "coder-high"
review = "local"
triage = "cheap"
reply = "openai:gpt-5.6-Terra"

[max_agent_steps]
review = 60
"""


ANTHROPIC = Provider("anthropic", "anthropic", api_key_env="ANTHROPIC_API_KEY")


OPENAI = Provider("openai", "openai-responses", api_key_env="OPENAI_API_KEY")


OLLAMA = Provider("ollama", "openai-chat", base_url="http://localhost:11434/v1")


GPU_BOX = Provider("gpu-box", "openai-chat", base_url="http://gpu-box:8000/v1")


def resolve(role: str = "plan") -> ModelSettings:
    return settings.model_settings([role])[role]


def test_default_model_of_the_file_is_used(config_file: Path) -> None:
    config_file.write_text(PROVIDERS_EXAMPLE, encoding="utf-8")
    write_profiles(PROVIDERS_PROFILES)

    assert resolve() == ModelSettings(ANTHROPIC, "claude-opus-5-5", "high", 120, 40)


def test_a_named_model_brings_its_provider_and_settings(
    config_file: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config_file.write_text(PROVIDERS_EXAMPLE, encoding="utf-8")
    write_profiles(PROVIDERS_PROFILES)
    monkeypatch.setenv("WONKA_MODEL", "local")

    assert resolve() == ModelSettings(GPU_BOX, "qwen3-coder", None, 600, 40)


def test_provider_prefix_selects_any_provider(
    config_file: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config_file.write_text(PROVIDERS_EXAMPLE, encoding="utf-8")
    write_profiles(PROVIDERS_PROFILES)
    monkeypatch.setenv("WONKA_MODEL", "gateway:meta-llama/llama-3.3-70b-instruct")

    found = resolve()

    assert found.model == "meta-llama/llama-3.3-70b-instruct"
    assert found.provider == Provider(
        "gateway", "openai-chat", "https://llm.example.com/v1", "GATEWAY_API_KEY"
    )


def test_a_prefix_that_is_no_provider_is_guessed(
    config_file: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config_file.write_text(PROVIDERS_EXAMPLE, encoding="utf-8")
    write_profiles(PROVIDERS_PROFILES)
    monkeypatch.setenv("WONKA_MODEL", "ft:gpt-4o:acme::abc")

    assert (resolve().provider, resolve().model) == (OPENAI, "ft:gpt-4o:acme::abc")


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


@pytest.mark.parametrize(
    ("provider", "model", "base_url"),
    [
        ("moonshot", "kimi-k2.6", "https://api.moonshot.cn/v1"),
        ("deepseek", "deepseek-v4-pro", "https://gateway.example/anthropic"),
        (
            "qwen",
            "qwen3.8-max",
            "https://eu-central-1.maas.qwencloudapi.com/apps/anthropic",
        ),
        ("zai", "glm-5.3", "https://open.bigmodel.cn/api/anthropic"),
        ("openrouter", "openrouter:openai/gpt-5", "https://gateway.example/v1"),
    ],
)
def test_a_provider_of_a_builtin_name_keeps_the_fields_it_leaves_out(
    config_file: Path,
    monkeypatch: pytest.MonkeyPatch,
    provider: str,
    model: str,
    base_url: str,
) -> None:
    config_file.write_text(
        f'[providers.{provider}]\nbase_url = "{base_url}"\n', encoding="utf-8"
    )
    monkeypatch.setenv("WONKA_MODEL", model)

    builtin = builtin_providers()[provider]
    assert resolve().provider == replace(builtin, base_url=base_url)


def test_a_profile_leaves_out_what_the_built_in_tuning_gives(
    config_file: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    write_profiles('[plain]\nprovider = "openai"\nmodel = "gpt-5"\n')
    monkeypatch.setenv("WONKA_MODEL", "plain")

    assert resolve() == ModelSettings(OPENAI, "gpt-5", "medium", 120, 40, 3)


def test_a_role_gets_exactly_the_settings_of_its_profile(config_file: Path) -> None:
    write_profiles(
        '[kimi]\nprovider = "moonshot"\nmodel = "kimi-k3.1-pro"\n'
        'reasoning_effort = "low"\ntimeout_seconds = 300\nmax_retries = 5\n'
    )
    config_file.write_text('[roles]\ncommit = "kimi"\n', encoding="utf-8")

    found = resolve("commit")

    assert found == ModelSettings(
        builtin_providers()["moonshot"], "kimi-k3.1-pro", "low", 300, 20, 5
    )
    assert found.profile == "kimi"
    assert resolve("plan").max_retries == 3


def test_a_profile_can_turn_retries_off(config_file: Path) -> None:
    write_profiles(
        '[kimi]\nprovider = "moonshot"\nmodel = "kimi-k3.1-pro"\nmax_retries = 0\n'
    )
    config_file.write_text('[roles]\ncommit = "kimi"\n', encoding="utf-8")

    assert resolve("commit").max_retries == 0


@pytest.mark.parametrize(
    ("provider", "sent"),
    [
        ("openai", ["none", "minimal", "low", "medium", "high", "xhigh", "max"]),
        ("ollama", ["none", "minimal", "low", "medium", "high", "xhigh", "max"]),
        ("anthropic", ["low", "low", "low", "medium", "high", "xhigh", "max"]),
        ("gemini", ["minimal", "minimal", "low", "medium", "high", "high", "high"]),
        ("moonshot", ["low", "low", "low", "high", "high", "max", "max"]),
        ("deepseek", ["low", "low", "low", "high", "high", "max", "max"]),
        ("qwen", ["low", "low", "low", "medium", "high", "xhigh", "max"]),
        ("zai", ["low", "low", "low", "high", "high", "max", "max"]),
        (
            "openrouter",
            ["none", "minimal", "low", "medium", "high", "xhigh", "xhigh"],
        ),
    ],
)
def test_each_provider_is_sent_its_own_name_for_every_level(
    config_file: Path, provider: str, sent: list[str]
) -> None:
    levels = ["none", "minimal", "low", "medium", "high", "xhigh", "max"]
    resolved = []
    for level in levels:
        write_profiles(
            f'[m]\nprovider = "{provider}"\nmodel = "x"\nreasoning_effort = "{level}"\n'
        )
        config_file.write_text('[roles]\ndefault = "m"\n', encoding="utf-8")
        resolved.append(resolve().reasoning_effort)

    assert resolved == sent


def test_a_profile_renames_levels_for_itself_only(config_file: Path) -> None:
    write_profiles(
        '[kimi]\nprovider = "moonshot"\nmodel = "kimi-k3.1-pro"\n'
        'reasoning_effort = "xhigh"\nefforts = { xhigh = "high", none = "off" }\n'
        '[kimi-off]\nprovider = "moonshot"\nmodel = "kimi-k3.1-pro"\n'
        'reasoning_effort = "none"\nefforts = { none = "off" }\n'
    )
    write_profiles(
        '[other]\nprovider = "moonshot"\nmodel = "kimi-k3"\n'
        'reasoning_effort = "xhigh"\n',
        "other",
    )
    config_file.write_text(
        '[roles]\ndefault = "kimi"\nreview = "kimi-off"\ncommit = "other"\n',
        encoding="utf-8",
    )

    assert resolve("plan").reasoning_effort == "high"
    assert resolve("review").reasoning_effort == "off"
    assert resolve("commit").reasoning_effort == "max"


def test_roles_use_their_configured_models(config_file: Path) -> None:
    config_file.write_text(ROLES_EXAMPLE, encoding="utf-8")
    write_profiles(ROLES_PROFILES)

    found = settings.model_settings()

    coder = ModelSettings(ANTHROPIC, "claude-opus-5-5", "medium", 120, 20)
    assert found["plan"].profile == "coder-high"
    assert found == {
        "plan": ModelSettings(ANTHROPIC, "claude-opus-5-5", "high", 120, 40),
        "implement": replace(coder, max_agent_steps=120),
        "review": ModelSettings(OLLAMA, "qwen3-coder", "medium", 600, 60),
        "refactor": replace(coder, max_agent_steps=60),
        "rebase": replace(coder, max_agent_steps=40),
        "triage": ModelSettings(ANTHROPIC, "claude-haiku-5-5", "medium", 120, 20),
        "amend": coder,
        "pull_request": coder,
        "commit": coder,
        "reply": ModelSettings(OPENAI, "gpt-5.6-Terra", "medium", 120, 20),
        "lessons": coder,
    }


def test_step_limits_come_from_the_role_then_default_then_built_in(
    config_file: Path,
) -> None:
    config_file.write_text("[max_agent_steps]\nimplement = 80\n", encoding="utf-8")
    assert (resolve("implement").max_agent_steps, resolve("plan").max_agent_steps) == (
        80,
        40,
    )
    assert resolve("review").max_agent_steps == 40

    config_file.write_text("[max_agent_steps]\nreview = 50\n", encoding="utf-8")
    assert resolve("implement").max_agent_steps == 120

    config_file.write_text(
        "[max_agent_steps]\ndefault = 30\nimplement = 80\n", encoding="utf-8"
    )
    assert (resolve("implement").max_agent_steps, resolve("plan").max_agent_steps) == (
        80,
        30,
    )
    assert resolve("review").max_agent_steps == 30

    config_file.write_text("[max_agent_steps]\nreview = 50\n", encoding="utf-8")
    assert resolve("review").max_agent_steps == 50


def test_without_a_default_role_the_default_model_is_used(config_file: Path) -> None:
    config_file.write_text(
        '[roles]\nplan = "anthropic:claude-opus-5-5"\n', encoding="utf-8"
    )

    assert resolve("implement").label == "openai:gpt-5.6-Terra"
    assert resolve("plan").label == "anthropic:claude-opus-5-5"


def test_wonka_model_replaces_only_roles_without_their_own_profile(
    config_file: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config_file.write_text(ROLES_EXAMPLE, encoding="utf-8")
    write_profiles(ROLES_PROFILES)
    monkeypatch.setenv("WONKA_MODEL", "ollama:qwen3:8b")

    found = settings.model_settings()

    assert {role: found[role].label for role in ROLES} == {
        "plan": "anthropic:claude-opus-5-5",
        "implement": "ollama:qwen3:8b",
        "review": "ollama:qwen3-coder",
        "refactor": "ollama:qwen3:8b",
        "rebase": "ollama:qwen3:8b",
        "triage": "anthropic:claude-haiku-5-5",
        "amend": "ollama:qwen3:8b",
        "pull_request": "ollama:qwen3:8b",
        "commit": "ollama:qwen3:8b",
        "reply": "openai:gpt-5.6-Terra",
        "lessons": "ollama:qwen3:8b",
    }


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
    (path.parent / "profiles").mkdir()
    (path.parent / "profiles" / "models.toml").write_text(
        PROVIDERS_PROFILES, encoding="utf-8"
    )

    assert resolve().label == "anthropic:claude-opus-5-5"


def test_a_missing_wonka_config_file_is_an_error(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("WONKA_CONFIG", str(tmp_path / "missing.toml"))

    with pytest.raises(ConfigError, match=r"missing\.toml does not exist"):
        resolve()


@pytest.mark.parametrize("value", ["", None])
def test_a_missing_key_of_a_configured_provider_stops_every_command(
    config_file: Path,
    value: str | None,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    config_file.write_text(PROVIDERS_EXAMPLE, encoding="utf-8")
    write_profiles(PROVIDERS_PROFILES)
    monkeypatch.setenv("WONKA_MODEL", "gateway:some/model")
    if value is None:
        monkeypatch.delenv("GATEWAY_API_KEY", raising=False)
    else:
        monkeypatch.setenv("GATEWAY_API_KEY", value)

    for arguments in (["plan", ISSUE_URL], ["apply", "plan.md"], ["work", "a/b"]):
        with pytest.raises(SystemExit, match="2"):
            cli.main(arguments)
        assert "GATEWAY_API_KEY is required" in capsys.readouterr().err


def test_plan_checks_only_the_key_of_the_plan_role(
    config_file: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    config_file.write_text(ROLES_EXAMPLE, encoding="utf-8")
    write_profiles(ROLES_PROFILES)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "anthropic-key")
    monkeypatch.delenv("OPENAI_API_KEY")

    with pytest.raises(SystemExit, match="2"):
        cli.main(["apply", "plan.md"])
    assert "OPENAI_API_KEY is required" in capsys.readouterr().err

    with pytest.raises(SystemExit, match="2"):
        cli.main(["plan", "not-a-url"])
    assert "Not an issue on https://github.com: not-a-url." in capsys.readouterr().err


def test_a_chosen_profile_replaces_every_role_and_keeps_step_limits(
    config_file: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config_file.write_text(ROLES_EXAMPLE, encoding="utf-8")
    write_profiles(ROLES_PROFILES)
    monkeypatch.setenv("WONKA_MODEL", "ollama:qwen3:8b")
    token = settings.set_profile("cheap")
    try:
        found = settings.model_settings()
    finally:
        settings.reset_profile(token)

    assert {role: found[role].profile for role in ROLES} == dict.fromkeys(
        ROLES, "cheap"
    )
    assert found["review"].max_agent_steps == 60
    assert found["implement"].max_agent_steps == 120
    assert found["plan"].max_agent_steps == 40
    assert settings.model_settings()["plan"].profile == "coder-high"


def test_a_chosen_profile_takes_only_profile_names(config_file: Path) -> None:
    config_file.write_text(ROLES_EXAMPLE, encoding="utf-8")
    write_profiles(ROLES_PROFILES)
    for name in ("missing", "anthropic:claude-opus-5-5", "claude-opus-5-5"):
        token = settings.set_profile(name)
        try:
            with pytest.raises(ConfigError, match=f"--profile {name}: no profile"):
                resolve()
        finally:
            settings.reset_profile(token)


def test_the_profile_option_runs_every_role_of_the_call(
    config_file: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config_file.write_text(ROLES_EXAMPLE, encoding="utf-8")
    write_profiles(ROLES_PROFILES)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "anthropic-key")
    monkeypatch.delenv("OPENAI_API_KEY")
    seen: list[dict[str, str]] = []

    def handler(args: object) -> int:
        seen.append({role: s.profile for role, s in settings.model_settings().items()})
        return 0

    monkeypatch.setattr(apply_command, "run", handler)
    monkeypatch.setattr(plan_command, "run", handler)
    monkeypatch.setattr(work_command, "run", handler)

    for arguments in (
        ["plan", "--profile", "cheap", ISSUE_URL],
        ["apply", "--profile", "cheap", "plan.md"],
        ["work", "--profile", "cheap", "a/b"],
    ):
        assert cli.main(arguments) == 0

    assert seen == [dict.fromkeys(ROLES, "cheap")] * 3
    assert settings.model_settings()["reply"].profile == "openai:gpt-5.6-Terra"


def test_the_profile_option_checks_only_its_provider_key(
    config_file: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    config_file.write_text(ROLES_EXAMPLE, encoding="utf-8")
    write_profiles(ROLES_PROFILES)
    monkeypatch.setenv("OPENAI_API_KEY", "openai-key")
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)

    with pytest.raises(SystemExit, match="2"):
        cli.main(["apply", "--profile", "cheap", "plan.md"])
    assert "ANTHROPIC_API_KEY is required" in capsys.readouterr().err

    monkeypatch.setenv("ANTHROPIC_API_KEY", "anthropic-key")
    monkeypatch.delenv("OPENAI_API_KEY")
    monkeypatch.setattr(apply_command, "run", lambda args: 0)
    assert cli.main(["apply", "--profile", "cheap", "plan.md"]) == 0


def test_an_unknown_profile_option_stops_before_the_command_runs(
    config_file: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    config_file.write_text(ROLES_EXAMPLE, encoding="utf-8")
    write_profiles(ROLES_PROFILES)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "anthropic-key")
    monkeypatch.setenv("OPENAI_API_KEY", "openai-key")
    ran: list[str] = []
    monkeypatch.setattr(plan_command, "run", lambda args: ran.append("plan"))

    with pytest.raises(SystemExit, match="2"):
        cli.main(["plan", "--profile", "glm-hihg", ISSUE_URL])
    assert "--profile glm-hihg: no profile" in capsys.readouterr().err
    assert ran == []


SHIPPED_PROFILES = Path(__file__).parents[1] / "profiles" / "example.toml"
COMMENT_MARK = "# "


def test_a_profiles_folder_with_only_the_shipped_example_gives_no_profiles(
    tmp_path: Path,
) -> None:
    (tmp_path / "profiles").mkdir()
    shutil.copy(SHIPPED_PROFILES, tmp_path / "profiles")
    path = tmp_path / "config.toml"
    path.write_text("", encoding="utf-8")

    assert load_config(path, required=True).profiles == {}


def test_the_shipped_example_without_comment_marks_gives_its_profiles(
    tmp_path: Path,
) -> None:
    text = SHIPPED_PROFILES.read_text(encoding="utf-8")
    uncommented = [line.removeprefix(COMMENT_MARK) for line in text.splitlines()]
    (tmp_path / "profiles").mkdir()
    (tmp_path / "profiles" / "models.toml").write_text(
        "\n".join(uncommented), encoding="utf-8"
    )
    path = tmp_path / "config.toml"
    path.write_text(
        '[roles]\ndefault = "opus-high"\ntriage = "haiku-low"\n', encoding="utf-8"
    )

    config = load_config(path, required=True)

    assert config.roles["default"].model == "claude-opus-5-5"
    assert config.roles["triage"].model == "claude-haiku-5-5"
    for table in tomllib.loads("\n".join(uncommented)).values():
        assert set(table) == {
            "provider",
            "model",
            "reasoning_effort",
            "timeout_seconds",
            "max_retries",
            "max_output_tokens",
            "efforts",
        }
