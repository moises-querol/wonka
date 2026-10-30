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
    ApplySettings,
    Config,
    ConfigError,
    GitHubSettings,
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

[profiles.coder]
provider = "anthropic"
model = "claude-opus-5-5"
reasoning_effort = "high"

[profiles.local]
provider = "gpu-box"
model = "qwen3-coder"
reasoning_effort = false
timeout_seconds = 600

[roles]
default = "coder"
"""

ROLES_EXAMPLE = """
[profiles.coder]
provider = "anthropic"
model = "claude-opus-5-5"
reasoning_effort = "medium"

[profiles.coder-high]
provider = "anthropic"
model = "claude-opus-5-5"
reasoning_effort = "high"

[profiles.local]
provider = "ollama"
model = "qwen3-coder"
timeout_seconds = 600

[profiles.cheap]
provider = "anthropic"
model = "claude-haiku-5-5"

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


@pytest.fixture
def config_file() -> Path:
    return Path(os.environ["WONKA_CONFIG"])


def resolve(role: str = "plan") -> ModelSettings:
    return settings.model_settings([role])[role]


def test_without_host_and_work_settings_github_com_and_no_selection() -> None:
    assert settings.github_host().web_url == "https://github.com"
    assert settings.organisation() is None
    assert settings.repositories() == ()


def test_host_and_work_settings_are_read_from_github(config_file: Path) -> None:
    config_file.write_text(
        '[github]\nurl = "https://ghe.example.com/"\norg = "acme"\n'
        'repositories = ["acme/widgets", "other/gadgets"]\n',
        encoding="utf-8",
    )

    assert settings.github_host().web_url == "https://ghe.example.com"
    assert settings.github_host().api_url == "https://ghe.example.com/api/v3"
    assert settings.organisation() == "acme"
    assert settings.repositories() == ("acme/widgets", "other/gadgets")


@pytest.mark.parametrize(
    ("setting", "message"),
    [
        ('url = "http://ghe.example.com"', "[github] has url 'http://ghe.example.com'"),
        ('url = "ghe.example.com"', "[github] has url 'ghe.example.com'"),
        ('org = "acme corp"', "[github] has org 'acme corp'"),
        ('repositories = ["acme"]', "[github] repositories has 'acme'"),
        ('repositories = ["acme/a/b"]', "[github] repositories has 'acme/a/b'"),
        ('repositories = "acme/widgets"', "[github] needs `repositories` as a list"),
    ],
)
def test_bad_host_and_work_settings_name_the_setting(
    config_file: Path, setting: str, message: str
) -> None:
    config_file.write_text(f"[github]\n{setting}\n", encoding="utf-8")

    with pytest.raises(ConfigError) as raised:
        settings.config()

    assert message in str(raised.value)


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


def test_a_profile_leaves_out_what_the_built_in_tuning_gives(
    config_file: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config_file.write_text(
        '[profiles.plain]\nprovider = "openai"\nmodel = "gpt-5"\n', encoding="utf-8"
    )
    monkeypatch.setenv("WONKA_MODEL", "plain")

    assert resolve() == ModelSettings(OPENAI, "gpt-5", "medium", 120, 20, 0)


def test_a_role_gets_exactly_the_settings_of_its_profile(config_file: Path) -> None:
    config_file.write_text(
        '[profiles.kimi]\nprovider = "moonshot"\nmodel = "kimi-k3.1-pro"\n'
        'reasoning_effort = "low"\ntimeout_seconds = 300\nmax_retries = 5\n'
        '[roles]\ncommit = "kimi"\n',
        encoding="utf-8",
    )

    found = resolve("commit")

    assert found == ModelSettings(
        builtin_providers()["moonshot"], "kimi-k3.1-pro", "low", 300, 20, 5
    )
    assert found.profile == "kimi"
    assert resolve("plan").max_retries == 0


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
            f'[profiles.m]\nprovider = "{provider}"\nmodel = "x"\n'
            f'reasoning_effort = "{level}"\n[roles]\ndefault = "m"\n',
            encoding="utf-8",
        )
        resolved.append(resolve().reasoning_effort)

    assert resolved == sent


def test_a_profile_renames_levels_for_itself_only(config_file: Path) -> None:
    config_file.write_text(
        '[profiles.kimi]\nprovider = "moonshot"\nmodel = "kimi-k3.1-pro"\n'
        'reasoning_effort = "xhigh"\nefforts = { xhigh = "high", none = "off" }\n'
        '[profiles.kimi-off]\nprovider = "moonshot"\nmodel = "kimi-k3.1-pro"\n'
        'reasoning_effort = "none"\nefforts = { none = "off" }\n'
        '[profiles.other]\nprovider = "moonshot"\nmodel = "kimi-k3"\n'
        'reasoning_effort = "xhigh"\n'
        '[roles]\ndefault = "kimi"\nreview = "kimi-off"\ncommit = "other"\n',
        encoding="utf-8",
    )

    assert resolve("plan").reasoning_effort == "high"
    assert resolve("review").reasoning_effort == "off"
    assert resolve("commit").reasoning_effort == "max"


def test_roles_use_their_configured_models(config_file: Path) -> None:
    config_file.write_text(ROLES_EXAMPLE, encoding="utf-8")

    found = settings.model_settings()

    coder = ModelSettings(ANTHROPIC, "claude-opus-5-5", "medium", 120, 20)
    assert found["plan"].profile == "coder-high"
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


def test_step_limits_come_from_the_role_then_default_then_twenty(
    config_file: Path,
) -> None:
    config_file.write_text("[max_agent_steps]\nimplement = 80\n", encoding="utf-8")
    assert (resolve("implement").max_agent_steps, resolve("plan").max_agent_steps) == (
        80,
        20,
    )
    assert resolve("review").max_agent_steps == 40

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
    monkeypatch.setenv("WONKA_MODEL", "ollama:qwen3:8b")

    found = settings.model_settings()

    assert {role: found[role].label for role in ROLES} == {
        "plan": "anthropic:claude-opus-5-5",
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
        'auto_merge = "S"\n'
        'skip_checks = ["lint", "deploy-*"]\napp_id = 42\napp_key_file = "app.pem"\n'
        "[apply]\nmax_rounds = 2\ncommand_timeout_seconds = 60\n"
        "agent_timeout_seconds = 900\n"
        '[paths]\nworkspace = "~/issues"\nprompts = "prompts"\n',
        encoding="utf-8",
    )

    loaded = settings.config()

    assert loaded.github == GitHubSettings(
        label="ready",
        branch_prefix="bot/",
        draft="never",
        auto_merge="S",
        skip_checks=("lint", "deploy-*"),
        app=AppCredentials("42", tmp_path / "settings" / "app.pem"),
    )
    assert settings.auto_merge() == "S"
    assert loaded.apply == ApplySettings(2, 60, 900)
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


@pytest.mark.parametrize(
    ("setting", "expected"),
    [("", "never"), ('\nauto_merge = "S"', "S"), ('\nauto_merge = "M"', "M")],
)
def test_auto_merge_merges_nothing_until_the_file_names_a_size(
    config_file: Path, setting: str, expected: str
) -> None:
    config_file.write_text(f"[github]{setting}\n", encoding="utf-8")

    assert settings.auto_merge() == expected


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

    assert (loaded.github, loaded.apply) == (GitHubSettings(), ApplySettings())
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
        ("[profiles\n", "invalid TOML"),
        ("[other]\n", "unknown field(s): other"),
        (
            '[profiles.m]\nprovider = "openai"\nmodel = "x"\nextra = 1\n',
            "unknown field(s): extra",
        ),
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
        ('[profiles.m]\nmodel = "gpt-5"\n', "needs `provider`"),
        ('[profiles.m]\nprovider = "openai"\n', "needs `model`"),
        (
            '[profiles.m]\nprovider = "nowhere"\nmodel = "x"\n',
            "unknown provider 'nowhere'",
        ),
        (
            '[profiles."a:b"]\nprovider = "openai"\nmodel = "x"\n',
            "may not contain ':'",
        ),
        ('[roles]\ndefault = "gpt-5"\n', "[roles] default names 'gpt-5'"),
        ('[roles]\nplan = "nowhere:gpt-5"\n', "[roles] plan names 'nowhere:gpt-5'"),
        ('[roles]\nplanning = "openai:x"\n', "[roles] has unknown role(s) planning"),
        ("[roles]\nplan = 3\n", "needs `plan` as a non-empty string"),
        ("[max_agent_steps]\nplanning = 5\n", "unknown role(s) planning"),
        ("[max_agent_steps]\ntriage = 5\n", "take(s) no step limit"),
        (
            '[profiles.m]\nprovider = "openai"\nmodel = "x"\nmax_retries = -1\n',
            "0 or more",
        ),
        (
            '[profiles.m]\nprovider = "openai"\nmodel = "x"\nreasoning_effort = true\n',
            "reasoning_effort",
        ),
        (
            '[profiles.m]\nprovider = "openai"\nmodel = "x"\n'
            'reasoning_effort = "turbo"\n',
            "use one of none, minimal, low, medium, high, xhigh, max, or false",
        ),
        (
            '[profiles.m]\nprovider = "openai"\nmodel = "x"\n'
            'efforts = { ultra = "y" }\n',
            "renames unknown level(s) ultra",
        ),
        (
            '[profiles.m]\nprovider = "openai"\nmodel = "x"\nefforts = { max = 1 }\n',
            "needs `max` as a non-empty string",
        ),
        (
            '[profiles.m]\nprovider = "openai"\nmodel = "x"\ntimeout_seconds = 0\n',
            "positive integer",
        ),
        (
            '[models.kimi]\nprovider = "moonshot"\nmodel = "k"\n',
            "`[models.kimi]` is now `[profiles.kimi]`",
        ),
        ("[implement]\nmax_rounds = 2\n", "`[implement]` is now `[apply]`"),
        (
            '[default]\nmodel = "openai:x"\n',
            "`[default]` is gone: its `model` is now `default` in [roles]",
        ),
        (
            '[roles.review]\nreasoning_effort = "high"\n',
            "`reasoning_effort` in [roles.review] belongs in the profile that "
            "review uses",
        ),
        (
            '[roles.plan]\nmodel = "openai:x"\nmax_agent_steps = 9\n',
            "`max_agent_steps` is `plan` in [max_agent_steps]",
        ),
        ('[github]\ndraft = "sometimes"\n', "has draft 'sometimes'"),
        ('[github]\nauto_merge = "XL"\n', "has auto_merge 'XL'"),
        ("[github]\nmax_open_pull_requests = 0\n", "positive integer"),
        ('[github]\nsquash = "yes"\n', "needs `squash` as true or false"),
        (
            "[github]\nrequire_approval = true\n",
            "`require_approval` is gone: `work` implements a plan as soon as",
        ),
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
        ('[serve]\naddress = "8080"\n', "use <host>:<port>"),
        ('[serve]\naddress = "localhost:99999"\n', "use <host>:<port>"),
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
        ("apply", "max_rounds"),
        ("max_agent_steps", "default"),
        ("max_agent_steps", "implement"),
        ("apply", "command_timeout_seconds"),
        ("apply", "agent_timeout_seconds"),
        ("serve", "workers"),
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


@pytest.mark.parametrize("command", ["plan", "apply", "work"])
def test_every_command_rejects_an_invalid_limit_before_any_work(
    config_file: Path,
    command: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    config_file.write_text("[apply]\nmax_rounds = 0\n", encoding="utf-8")

    def unexpected(args: object) -> None:
        raise AssertionError(f"{command} did repository or model work")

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

    error = " ".join(capsys.readouterr().err.split())
    assert str(config_file) in error
    assert "max_rounds" in error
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

    for arguments in (["plan", ISSUE_URL], ["apply", "plan.md"], ["work", "a/b"]):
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
        cli.main(["apply", "plan.md"])
    assert "OPENAI_API_KEY is required" in capsys.readouterr().err

    with pytest.raises(SystemExit, match="2"):
        cli.main(["plan", "not-a-url"])
    assert "Not a GitHub issue URL" in capsys.readouterr().err


def test_the_example_config_file_states_the_defaults() -> None:
    example = Path(__file__).parents[1] / "config.example.toml"

    assert load_config(example, required=True) == Config()
