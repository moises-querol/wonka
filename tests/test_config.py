from __future__ import annotations

import os
from dataclasses import replace
from pathlib import Path

import pytest
from helpers import ISSUE_URL

from wonka import cli, settings
from wonka.config import (
    ROLES,
    AppCredentials,
    Config,
    ConfigError,
    GitHubSettings,
    ImplementSettings,
    Paths,
    load_config,
)
from wonka.git import Trust
from wonka.models import ModelSettings, Provider, builtin_providers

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


def test_a_named_model_without_settings_uses_those_of_default(
    config_file: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config_file.write_text(
        '[models.plain]\nprovider = "openai"\nmodel = "gpt-5"\n'
        '[default]\nreasoning_effort = "low"\ntimeout_seconds = 300\n'
        "max_agent_steps = 40\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("WONKA_MODEL", "plain")

    assert resolve() == ModelSettings(OPENAI, "gpt-5", "low", 300, 40)


def test_a_model_retries_unless_its_role_turns_retries_off(
    config_file: Path,
) -> None:
    config_file.write_text(
        '[models.kimi]\nprovider = "moonshot"\nmodel = "kimi-k3.1-pro"\n'
        'max_retries = 5\n[default]\nmodel = "kimi"\n'
        "[roles.commit]\nmax_retries = 0\n",
        encoding="utf-8",
    )

    assert resolve("plan").max_retries == 5
    assert resolve("commit").max_retries == 0


def test_models_make_no_retries_by_default(config_file: Path) -> None:
    config_file.write_text(PROVIDERS_EXAMPLE, encoding="utf-8")

    assert resolve().max_retries == 0


@pytest.mark.parametrize(
    ("provider", "sent"),
    [
        ("openai", ["none", "minimal", "low", "medium", "high", "xhigh", "max"]),
        ("ollama", ["none", "minimal", "low", "medium", "high", "xhigh", "max"]),
        ("anthropic", ["low", "low", "low", "medium", "high", "xhigh", "max"]),
        ("moonshot", ["low", "low", "low", "high", "high", "max", "max"]),
        ("deepseek", ["low", "low", "low", "high", "high", "max", "max"]),
    ],
)
def test_each_provider_is_sent_its_own_name_for_every_level(
    config_file: Path, provider: str, sent: list[str]
) -> None:
    levels = ["none", "minimal", "low", "medium", "high", "xhigh", "max"]
    resolved = []
    for level in levels:
        config_file.write_text(
            f'[models.m]\nprovider = "{provider}"\nmodel = "x"\n'
            f'reasoning_effort = "{level}"\n[default]\nmodel = "m"\n',
            encoding="utf-8",
        )
        resolved.append(resolve().reasoning_effort)

    assert resolved == sent


def test_a_model_renames_levels_for_itself_only(config_file: Path) -> None:
    config_file.write_text(
        '[models.kimi]\nprovider = "moonshot"\nmodel = "kimi-k3.1-pro"\n'
        'efforts = { xhigh = "high", none = "off" }\n'
        '[models.other]\nprovider = "moonshot"\nmodel = "kimi-k3"\n'
        '[default]\nmodel = "kimi"\nreasoning_effort = "xhigh"\n'
        '[roles.review]\nreasoning_effort = "none"\n'
        '[roles.commit]\nmodel = "other"\n',
        encoding="utf-8",
    )

    assert resolve("plan").reasoning_effort == "high"
    assert resolve("review").reasoning_effort == "off"
    assert resolve("commit").reasoning_effort == "max"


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


def test_settings_come_from_role_then_model_then_default(
    config_file: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config_file.write_text(
        '[models.slow]\nprovider = "ollama"\nmodel = "big"\n'
        'max_agent_steps = 50\ntimeout_seconds = 500\nreasoning_effort = "low"\n'
        '[default]\nmodel = "slow"\nmax_agent_steps = 30\ntimeout_seconds = 100\n'
        'reasoning_effort = "high"\n'
        "[roles.implement]\nmax_agent_steps = 80\ntimeout_seconds = 900\n"
        "reasoning_effort = false\n",
        encoding="utf-8",
    )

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


def test_the_settings_of_the_commands_come_from_the_file(
    config_file: Path, tmp_path: Path
) -> None:
    (tmp_path / "settings" / "app.pem").write_text("key", encoding="utf-8")
    config_file.write_text(
        '[github]\nlabel = "ready"\nbranch_prefix = "bot/"\ndraft = "never"\n'
        'skip_checks = ["lint", "deploy-*"]\napp_id = 42\napp_key_file = "app.pem"\n'
        "[implement]\nmax_rounds = 2\ncommand_timeout_seconds = 60\n"
        '[paths]\nworkspace = "~/issues"\nprompts = "prompts"\n',
        encoding="utf-8",
    )

    loaded = settings.config()

    assert loaded.github == GitHubSettings(
        label="ready",
        branch_prefix="bot/",
        draft="never",
        skip_checks=("lint", "deploy-*"),
        app=AppCredentials("42", tmp_path / "settings" / "app.pem"),
    )
    assert loaded.implement == ImplementSettings(2, 60)
    assert loaded.paths == Paths(
        Path("~/issues").expanduser(), tmp_path / "settings" / "prompts"
    )


def test_the_open_pull_request_limit_comes_from_the_file(config_file: Path) -> None:
    config_file.write_text("[github]\nmax_open_pull_requests = 3\n", encoding="utf-8")

    assert settings.max_open_pull_requests() == 3


def test_whose_comments_are_trusted_comes_from_the_file(config_file: Path) -> None:
    config_file.write_text(
        '[github]\ntrusted_associations = ["OWNER", "MEMBER"]\n'
        'trusted_logins = ["CodeRabbitAI[bot]"]\nmax_bot_runs = 5\n',
        encoding="utf-8",
    )

    assert settings.trust() == Trust(
        frozenset({"OWNER", "MEMBER"}), frozenset({"coderabbitai[bot]"})
    )
    assert settings.max_bot_runs() == 5


def test_owners_members_and_collaborators_are_trusted_by_default(
    config_file: Path,
) -> None:
    config_file.write_text("", encoding="utf-8")

    assert settings.trust() == Trust(
        frozenset({"OWNER", "MEMBER", "COLLABORATOR"}), frozenset()
    )
    assert settings.max_bot_runs() == 3


def test_branches_catch_up_by_rebase_unless_the_file_says_merge(
    config_file: Path,
) -> None:
    config_file.write_text("", encoding="utf-8")
    assert settings.branch_update() == "rebase"

    config_file.write_text('[github]\nbranch_update = "merge"\n', encoding="utf-8")
    assert settings.branch_update() == "merge"


def test_the_base_branch_comes_from_the_file(config_file: Path) -> None:
    config_file.write_text('[github]\nbase_branch = "develop"\n', encoding="utf-8")

    assert settings.base_branch() == "develop"


def test_the_commit_email_domain_comes_from_the_file(config_file: Path) -> None:
    config_file.write_text(
        '[github]\ncommit_email_domain = "acme.com"\n', encoding="utf-8"
    )

    assert settings.config().github.commit_email_domain == "acme.com"


def test_the_commands_have_defaults_without_a_file(config_file: Path) -> None:
    config_file.write_text("", encoding="utf-8")

    loaded = settings.config()

    assert (loaded.github, loaded.implement) == (GitHubSettings(), ImplementSettings())
    assert loaded.paths.workspace == Path("~/.wonka/workspace").expanduser()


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
        ("[roles.plan]\nmax_retries = -1\n", "0 or more"),
        ("[roles.plan]\nmax_retries = true\n", "0 or more"),
        ("[roles.plan]\nreasoning_effort = true\n", "reasoning_effort"),
        (
            '[roles.plan]\nreasoning_effort = "turbo"\n',
            "use one of none, minimal, low, medium, high, xhigh, max, or false",
        ),
        (
            '[models.m]\nprovider = "openai"\nmodel = "x"\nefforts = { ultra = "y" }\n',
            "renames unknown level(s) ultra",
        ),
        (
            '[models.m]\nprovider = "openai"\nmodel = "x"\nefforts = { max = 1 }\n',
            "needs `max` as a non-empty string",
        ),
        ("[default]\ntimeout_seconds = 0\n", "positive integer"),
        ('[github]\ndraft = "sometimes"\n', "has draft 'sometimes'"),
        ("[github]\nmax_open_pull_requests = 0\n", "positive integer"),
        ('[github]\nsquash = "yes"\n', "needs `squash` as true or false"),
        ('[github]\nskip_checks = "lint"\n', "list of strings"),
        (
            '[github]\ntrusted_associations = ["CONTRIBUTOR"]\n',
            "use a non-empty list of OWNER, MEMBER, COLLABORATOR",
        ),
        (
            "[github]\ntrusted_associations = []\n",
            "use a non-empty list of OWNER, MEMBER, COLLABORATOR",
        ),
        ('[github]\ntrusted_logins = "bot"\n', "list of strings"),
        ("[github]\nmax_bot_runs = 0\n", "`max_bot_runs` as a positive integer"),
        (
            '[github]\nresolve_threads = "mine"\n',
            "has resolve_threads 'mine'; use one of bots, always, never",
        ),
        ("[github]\nother = 1\n", "unknown field(s): other"),
        ('[github]\nbase_branch = ""\n', "needs `base_branch` as a non-empty string"),
        (
            '[github]\nbranch_update = "squash"\n',
            "has branch_update 'squash'; use one of rebase, merge",
        ),
        ("[github]\napp_id = 1\n", "needs `app_key_file` too"),
        ('[github]\ncommit_email_domain = "bot@acme.com"\n', "use a domain"),
        ('[github]\ncommit_email_domain = "acme.com>"\n', "use a domain"),
        (
            '[github]\napp_id = 1\napp_key_file = "app.pem"\n'
            'commit_email_domain = "acme.com"\n',
            "commit_email_domain with a GitHub App",
        ),
        ("[implement]\nmax_rounds = 0\n", "positive integer"),
        ("[paths]\nworkspace = 3\n", "non-empty string"),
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


@pytest.mark.parametrize(
    ("section", "setting"),
    [
        ("implement", "max_rounds"),
        ("default", "max_agent_steps"),
        ("default", "timeout_seconds"),
        ("implement", "command_timeout_seconds"),
    ],
)
@pytest.mark.parametrize("value", ["0", "-1", "1.5", '"one"', "true"])
def test_every_limit_rejects_invalid_toml_values(
    config_file: Path, section: str, setting: str, value: str
) -> None:
    config_file.write_text(f"[{section}]\n{setting} = {value}\n", encoding="utf-8")

    with pytest.raises(ConfigError) as raised:
        settings.config()

    error = str(raised.value)
    assert str(config_file) in error
    assert f"[{section}] needs `{setting}` as a positive integer." in error


@pytest.mark.parametrize("command", ["plan", "implement", "work"])
@pytest.mark.parametrize(
    ("section", "setting"),
    [
        ("implement", "max_rounds"),
        ("default", "max_agent_steps"),
        ("default", "timeout_seconds"),
        ("implement", "command_timeout_seconds"),
    ],
)
def test_every_command_rejects_every_invalid_limit_before_any_work(
    config_file: Path,
    command: str,
    section: str,
    setting: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    config_file.write_text(f"[{section}]\n{setting} = 0\n", encoding="utf-8")

    def unexpected(args: object) -> None:
        raise AssertionError(f"{command} did repository or model work")

    monkeypatch.setattr(cli.plan_command, "run", unexpected)
    monkeypatch.setattr(cli.implement_command, "run", unexpected)
    monkeypatch.setattr(cli.work_command, "run", unexpected)
    arguments = {
        "plan": ["plan", ISSUE_URL],
        "implement": ["implement", "plan.md"],
        "work": ["work", "acme/widgets"],
    }

    with pytest.raises(SystemExit, match="2"):
        cli.main(arguments[command])

    error = " ".join(capsys.readouterr().err.split())
    assert str(config_file) in error
    assert setting in error
    assert "positive integer" in error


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


def test_the_example_config_file_states_the_defaults() -> None:
    example = Path(__file__).parents[1] / "config.example.toml"

    assert load_config(example, required=True) == Config()
