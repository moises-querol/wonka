from __future__ import annotations

import os
import re
from dataclasses import replace
from pathlib import Path

import pytest
from helpers import ISSUE_URL, write_profiles

from wonka import cli, settings
from wonka.config import (
    ROLES,
    AppCredentials,
    ApplySettings,
    BudgetSettings,
    Config,
    GitHubSettings,
    Paths,
    RepositorySettings,
    ServeSettings,
)
from wonka.config_file import ConfigError, load_config
from wonka.git import Trust
from wonka.models import ModelSettings, Provider, builtin_providers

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


@pytest.fixture
def config_file() -> Path:
    return Path(os.environ["WONKA_CONFIG"])


def resolve(role: str = "plan") -> ModelSettings:
    return settings.model_settings([role])[role]


def test_host_and_work_settings_are_read_from_github(config_file: Path) -> None:
    config_file.write_text(
        '[github]\nurl = "https://ghe.example.com/"\norg = "acme"\n'
        'repositories = ["acme/widgets", "other/gadgets"]\n',
        encoding="utf-8",
    )

    assert settings.github_host().web_url == "https://ghe.example.com"
    assert settings.github_host().api_url == "https://ghe.example.com/api/v3"
    assert settings.organisation() == "acme"
    assert settings.github_repositories() == ("acme/widgets", "other/gadgets")


def test_repository_toolchain_overrides_are_read_by_slug(config_file: Path) -> None:
    config_file.write_text(
        '[repositories."acme/widgets"]\n'
        'image = "localhost/wonka-python"\n'
        'install = "uv sync --frozen"\n'
        'test = "pytest -q"\n'
        'lint = ["ruff check", "ruff format"]\n',
        encoding="utf-8",
    )

    assert settings.repositories() == {
        "acme/widgets": RepositorySettings(
            image="localhost/wonka-python",
            install="uv sync --frozen",
            test="pytest -q",
            lint=("ruff check", "ruff format"),
        )
    }


def test_repository_folders_are_read_relative_to_its_root(config_file: Path) -> None:
    config_file.write_text(
        '[repositories."acme/widgets"]\nfolders = ["apps/web/", "api"]\n',
        encoding="utf-8",
    )

    assert settings.repositories()["acme/widgets"].folders == ("apps/web", "api")


@pytest.mark.parametrize("folder", ["../other", "/srv/web", ".", "web/../.."])
def test_a_repository_folder_outside_it_is_refused(
    config_file: Path, folder: str
) -> None:
    config_file.write_text(
        f'[repositories."acme/widgets"]\nfolders = ["{folder}"]\n',
        encoding="utf-8",
    )

    with pytest.raises(ValueError, match="`folders` takes paths inside the repository"):
        settings.repositories()


def test_toolchain_images_are_read_by_toolchain(config_file: Path) -> None:
    config_file.write_text(
        '[toolchains.node]\nimage = "node:26"\n'
        '[toolchains.go]\nimage = "golang:1.24"\n',
        encoding="utf-8",
    )

    assert settings.toolchain_image("node") == "node:26"
    assert settings.toolchain_image("go") == "golang:1.24"


@pytest.mark.parametrize(
    ("toml", "message"),
    [
        ('[toolchains.ruby]\nimage = "x"\n', "use one of python, go, node"),
        ('[toolchains.node]\ntest = "x"\n', "has unknown field(s): test"),
    ],
)
def test_a_toolchain_table_takes_only_a_sandbox_toolchains_image(
    config_file: Path, toml: str, message: str
) -> None:
    config_file.write_text(toml, encoding="utf-8")

    with pytest.raises(ConfigError, match=re.escape(message)):
        settings.config()


@pytest.mark.parametrize(
    ("setting", "message"),
    [
        ('url = "http://ghe.example.com"', "[github] has url 'http://ghe.example.com'"),
        ('url = "ghe.example.com"', "[github] has url 'ghe.example.com'"),
        ('org = "acme corp"', "[github] has org 'acme corp'"),
        ('repositories = ["acme"]', "[github] repositories has 'acme'"),
        ('repositories = ["acme/a/b"]', "[github] repositories has 'acme/a/b'"),
        ('repositories = "acme/widgets"', "[github] needs `repositories` as a list"),
        ('code_repositories = ["widgets"]', "[github] code_repositories has 'widgets'"),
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


def test_the_settings_of_the_commands_come_from_the_file(
    config_file: Path, tmp_path: Path
) -> None:
    (tmp_path / "settings" / "app.pem").write_text("key", encoding="utf-8")
    config_file.write_text(
        '[github]\nlabel = "ready"\nbranch_prefix = "bot/"\ndraft = "never"\n'
        'auto_merge = "S"\n'
        'skip_checks = ["lint", "deploy-*"]\napp_id = 42\napp_key_file = "app.pem"\n'
        "[apply]\nmax_rounds = 2\ncommand_timeout_seconds = 60\n"
        "agent_timeout_seconds = 900\nmax_opened_issues = 1\n"
        "[budget]\nmax_tokens_per_repository_per_day = 9000\n"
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
    assert loaded.apply == ApplySettings(2, 60, 900, 1)
    assert loaded.budget == BudgetSettings(max_tokens_per_repository_per_day=9000)
    assert settings.max_tokens_per_repository_per_day() == 9000
    assert loaded.paths == Paths(
        Path("~/issues").expanduser(), tmp_path / "settings" / "prompts"
    )


def test_config_auto_merge_yolo(config_file: Path) -> None:
    config_file.write_text('[github]\nauto_merge = "yolo"\n', encoding="utf-8")
    loaded = settings.config()
    assert loaded.github.auto_merge == "yolo"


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


def test_an_empty_skip_list_replaces_the_default(config_file: Path) -> None:
    config_file.write_text("", encoding="utf-8")
    assert settings.skipped_checks() == (".github/dependabot.yml",)

    config_file.write_text("[github]\nskip_checks = []\n", encoding="utf-8")
    assert settings.skipped_checks() == ()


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


@pytest.mark.parametrize(
    ("text", "problem"),
    [
        ("[roles\n", "invalid TOML"),
        ("[other]\n", "unknown field(s): other"),
        (
            '[profiles.m]\nprovider = "openai"\nmodel = "x"\n',
            "unknown field(s): profiles",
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
        ('[roles]\ndefault = "gpt-5"\n', "[roles] default names 'gpt-5'"),
        ('[roles]\nplan = "nowhere:gpt-5"\n', "[roles] plan names 'nowhere:gpt-5'"),
        ('[roles]\nplanning = "openai:x"\n', "[roles] has unknown role(s) planning"),
        ("[roles]\nplan = 3\n", "needs `plan` as a non-empty string"),
        ("[max_agent_steps]\nplanning = 5\n", "unknown role(s) planning"),
        ("[max_agent_steps]\ntriage = 5\n", "take(s) no step limit"),
        ('[github]\ndraft = "sometimes"\n', "has draft 'sometimes'"),
        ('[github]\nauto_merge = "XL"\n', "has auto_merge 'XL'"),
        ("[github]\nmax_open_pull_requests = 0\n", "positive integer"),
        ('[github]\nsquash = "yes"\n', "needs `squash` as true or false"),
        ("[github]\nread_check = 1\n", "needs `read_check` as true or false"),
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
        ("[toolchains.python]\nimage = 3\n", "needs `image` as a non-empty string"),
        ('[toolchains.python]\nimage = ""\n', "needs `image` as a non-empty string"),
        ('[sandbox]\nimage = "x"\n', "the file has unknown field(s): sandbox"),
        (
            '[repositories."acme"]\ninstall = "make install"\n',
            "use <owner>/<repository> as the key",
        ),
        (
            '[repositories."acme/widgets"]\nsteps = 3\n',
            "unknown field(s): steps",
        ),
        (
            '[repositories."acme/widgets"]\ninstall = 3\n',
            "needs `install` as a non-empty string",
        ),
        (
            '[repositories."acme/widgets"]\nlint = "ruff"\n',
            "needs `lint` as a list of strings",
        ),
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
    ("text", "problem"),
    [
        ("[m\n", "invalid TOML"),
        ("m = 1\n", "[m] must be a table"),
        (
            '[m]\nprovider = "openai"\nmodel = "x"\nextra = 1\n',
            "unknown field(s): extra",
        ),
        ('[m]\nmodel = "gpt-5"\n', "needs `provider`"),
        ('[m]\nprovider = "openai"\n', "needs `model`"),
        (
            '[m]\nprovider = "nowhere"\nmodel = "x"\n',
            "unknown provider 'nowhere'",
        ),
        (
            '["a:b"]\nprovider = "openai"\nmodel = "x"\n',
            "may not contain ':'",
        ),
        (
            '[m]\nprovider = "openai"\nmodel = "x"\nmax_retries = -1\n',
            "0 or more",
        ),
        (
            '[m]\nprovider = "openai"\nmodel = "x"\nreasoning_effort = true\n',
            "reasoning_effort",
        ),
        (
            '[m]\nprovider = "openai"\nmodel = "x"\nreasoning_effort = "turbo"\n',
            "use one of none, minimal, low, medium, high, xhigh, max, or false",
        ),
        (
            '[m]\nprovider = "openai"\nmodel = "x"\nefforts = { ultra = "y" }\n',
            "renames unknown level(s) ultra",
        ),
        (
            '[m]\nprovider = "openai"\nmodel = "x"\nefforts = { max = 1 }\n',
            "needs `max` as a non-empty string",
        ),
        (
            '[m]\nprovider = "openai"\nmodel = "x"\ntimeout_seconds = 0\n',
            "positive integer",
        ),
        (
            '[m]\nprovider = "openai"\nmodel = "x"\nmax_output_tokens = 0\n',
            "needs `max_output_tokens` as a positive integer",
        ),
    ],
)
def test_a_broken_profile_stops_the_cli_naming_its_file(
    config_file: Path, text: str, problem: str, capsys: pytest.CaptureFixture[str]
) -> None:
    write_profiles(text, "broken")

    with pytest.raises(SystemExit, match="2"):
        cli.main(["plan", ISSUE_URL])

    error = " ".join(capsys.readouterr().err.split())
    assert str(config_file.parent / "profiles" / "broken.toml") in error
    assert problem in error


def test_a_profile_defined_in_two_files_is_an_error(config_file: Path) -> None:
    write_profiles('[m]\nprovider = "openai"\nmodel = "x"\n', "a")
    write_profiles('[m]\nprovider = "openai"\nmodel = "y"\n', "b")

    with pytest.raises(ConfigError, match=r"b\.toml: \[m\] is defined in .*a\.toml"):
        load_config(config_file, required=True)


def test_profiles_are_read_without_a_config_file(tmp_path: Path) -> None:
    (tmp_path / "profiles").mkdir()
    (tmp_path / "profiles" / "models.toml").write_text(
        '[m]\nprovider = "openai"\nmodel = "x"\n', encoding="utf-8"
    )

    loaded = load_config(tmp_path / "config.toml", required=False)

    assert loaded.profiles["m"].model == "x"


@pytest.mark.parametrize(
    ("section", "setting", "value"),
    [
        *[("apply", "max_rounds", v) for v in ("0", "-1", "1.5", '"one"', "true")],
        ("max_agent_steps", "default", "0"),
        ("max_agent_steps", "implement", "0"),
        ("apply", "command_timeout_seconds", "0"),
        ("apply", "agent_timeout_seconds", "0"),
        ("apply", "max_opened_issues", "0"),
        *[
            ("budget", "max_tokens_per_repository_per_day", v)
            for v in ("0", "-1", "1.5", '"many"', "true")
        ],
        ("serve", "workers", "0"),
        *[("serve", "shutdown_seconds", v) for v in ("0", "-5", '"soon"', "true")],
    ],
)
def test_every_limit_rejects_invalid_toml_values(
    config_file: Path, section: str, setting: str, value: str
) -> None:
    config_file.write_text(f"[{section}]\n{setting} = {value}\n", encoding="utf-8")

    with pytest.raises(ConfigError) as raised:
        settings.config()

    error = str(raised.value)
    assert str(config_file) in error
    assert f"[{section}] needs `{setting}` as a positive integer." in error


def test_serve_reads_its_shutdown_limit_beside_its_address(
    config_file: Path,
) -> None:
    config_file.write_text(
        '[serve]\naddress = "10.0.0.5:9000"\nshutdown_seconds = 30\n',
        encoding="utf-8",
    )

    assert settings.config().serve == ServeSettings("10.0.0.5", 9000, 2, 30)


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
    assert "Not a GitHub issue URL" in capsys.readouterr().err


def test_the_example_config_file_states_the_defaults(tmp_path: Path) -> None:
    example = tmp_path / "config.toml"
    source = Path(__file__).parents[1] / "config.example.toml"
    example.write_text(source.read_text(encoding="utf-8"), encoding="utf-8")

    assert load_config(example, required=True) == Config()


def test_open_pull_requests_are_limited_to_five_unless_configured(
    config_file: Path,
) -> None:
    config_file.write_text("", encoding="utf-8")
    assert settings.max_open_pull_requests() == 5

    config_file.write_text("[github]\nmax_open_pull_requests = 9\n", encoding="utf-8")
    assert settings.max_open_pull_requests() == 9
