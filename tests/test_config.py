from __future__ import annotations

import re
from dataclasses import replace
from pathlib import Path

import pytest
from helpers import ISSUE_URL, write_profiles

from wonka import cli, settings
from wonka.apply import command as apply_command
from wonka.config import (
    AppCredentials,
    ApplySettings,
    BudgetSettings,
    Config,
    DependencySettings,
    GitHubSettings,
    Paths,
    RepositorySettings,
    RetentionSettings,
    ServeSettings,
    ToolchainImage,
)
from wonka.config_file import ConfigError, load_config
from wonka.git import Trust
from wonka.plan import command as plan_command
from wonka.work import command as work_command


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
        '[toolchains.go]\nimage = "golang:{version}"\ndefault_version = "1.25"\n',
        encoding="utf-8",
    )

    assert settings.toolchain_image("node") == ToolchainImage("node:26", "lts")
    assert settings.toolchain_image("go") == ToolchainImage("golang:{version}", "1.25")


def test_without_a_config_file_every_toolchain_runs_the_shipped_image(
    tmp_path: Path,
) -> None:
    loaded = load_config(tmp_path / "missing.toml", required=False)

    assert loaded.toolchains == {
        "python": ToolchainImage("ghcr.io/astral-sh/uv:debian"),
        "go": ToolchainImage("docker.io/library/golang:{version}", "1"),
        "node": ToolchainImage("docker.io/library/node:{version}", "lts"),
        "rust": ToolchainImage("docker.io/library/rust:{version}", "1"),
    }


def test_dependency_settings_default_to_the_strict_common_case(tmp_path: Path) -> None:
    loaded = load_config(tmp_path / "missing.toml", required=False)

    assert loaded.dependencies == DependencySettings("auto", 7, "high")


@pytest.mark.parametrize(
    ("toml", "expected"),
    [
        ('new_packages = "never"', DependencySettings(new_packages="never")),
        ("min_age_days = 0", DependencySettings(min_age_days=0)),
        ('refuse_severity = "low"', DependencySettings(refuse_severity="low")),
        (
            'new_packages = "ask"\nmin_age_days = 30\nrefuse_severity = "critical"',
            DependencySettings("ask", 30, "critical"),
        ),
    ],
)
def test_a_dependency_key_the_file_sets_replaces_only_that_default(
    config_file: Path, toml: str, expected: DependencySettings
) -> None:
    config_file.write_text(f"[dependencies]\n{toml}\n", encoding="utf-8")

    assert settings.dependencies() == expected


def test_without_a_config_file_the_shipped_retention_holds(tmp_path: Path) -> None:
    loaded = load_config(tmp_path / "missing.toml", required=False)

    assert loaded.retention == RetentionSettings(
        clone_days=0, record_days=30, lessons=True
    )
    assert loaded.retention == RetentionSettings()


@pytest.mark.parametrize(
    ("toml", "expected"),
    [
        ("clone_days = 2", RetentionSettings(clone_days=2)),
        ("record_days = 0", RetentionSettings(record_days=0)),
        ("lessons = false", RetentionSettings(lessons=False)),
        (
            "clone_days = 0\nrecord_days = 0\nlessons = false",
            RetentionSettings(0, 0, lessons=False),
        ),
    ],
)
def test_a_retention_key_the_file_sets_replaces_only_that_shipped_key(
    config_file: Path, toml: str, expected: RetentionSettings
) -> None:
    config_file.write_text(f"[retention]\n{toml}\n", encoding="utf-8")

    assert settings.retention() == expected


def test_a_toolchain_key_the_file_sets_replaces_only_that_shipped_key(
    config_file: Path,
) -> None:
    config_file.write_text(
        '[toolchains.node]\ndefault_version = "22"\n', encoding="utf-8"
    )

    assert settings.toolchain_image("node") == ToolchainImage(
        "docker.io/library/node:{version}", "22"
    )


@pytest.mark.parametrize(
    ("toml", "message"),
    [
        ('[toolchains.ruby]\nimage = "x"\n', "use one of python, go, node"),
        ('[toolchains.node]\ntest = "x"\n', "has unknown field(s): test"),
        ("[toolchains.go]\ndefault_version = 1\n", "`default_version` as a non-empty"),
        ('[toolchains.go]\nimage = ""\n', "`image` as a non-empty string"),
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


def test_the_settings_of_the_commands_come_from_the_file(
    config_file: Path, tmp_path: Path
) -> None:
    (tmp_path / "settings" / "app.pem").write_text("key", encoding="utf-8")
    config_file.write_text(
        '[github]\nlabel = "ready"\nbranch_prefix = "bot/"\ndraft = "never"\n'
        'auto_merge = "S"\n'
        'skip_checks = ["lint", "deploy-*"]\napp_id = 42\napp_key_file = "app.pem"\n'
        "[apply]\nmax_rounds = 2\ncommand_timeout_seconds = 60\n"
        "agent_timeout_seconds = 900\nmax_opened_issues = 1\nwork_filed_bugs = true\n"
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
    assert loaded.apply == ApplySettings(2, 60, 900, 1, work_filed_bugs=True)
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
        (
            '[apply]\nwork_filed_bugs = "yes"\n',
            "[apply] needs `work_filed_bugs` as true or false",
        ),
        ("[github]\nread_check = true\n", "has unknown field(s): read_check"),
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
        ('[sandbox]\nimage = "x"\n', "[sandbox] has unknown field(s): image"),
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
        (
            "[retention]\nclone_days = -1\n",
            "[retention] needs `clone_days` as a whole number, 0 or more",
        ),
        (
            '[retention]\nrecord_days = "30"\n',
            "[retention] needs `record_days` as a whole number, 0 or more",
        ),
        (
            "[retention]\nrecord_days = 1.5\n",
            "[retention] needs `record_days` as a whole number, 0 or more",
        ),
        ('[retention]\nlessons = "no"\n', "[retention] needs `lessons` as true"),
        ("[retention]\nlogs_days = 3\n", "[retention] has unknown field(s)"),
        (
            '[dependencies]\nnew_packages = "always"\n',
            "[dependencies] has new_packages 'always'; use one of auto, ask, never.",
        ),
        (
            "[dependencies]\nnew_packages = true\n",
            "[dependencies] has new_packages True; use one of auto, ask, never.",
        ),
        (
            '[dependencies]\nrefuse_severity = "medium"\n',
            "[dependencies] has refuse_severity 'medium'; use one of low, moderate, "
            "high, critical.",
        ),
        *(
            (
                f"[dependencies]\nmin_age_days = {value}\n",
                "[dependencies] needs `min_age_days` as a whole number, 0 or more",
            )
            for value in ("-1", "1.5", "true", '"7"')
        ),
        ("[dependencies]\nosv = false\n", "[dependencies] has unknown field(s): osv"),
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

    monkeypatch.setattr(plan_command, "GitHub", no_github)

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

    monkeypatch.setattr(plan_command, "run", unexpected)
    monkeypatch.setattr(apply_command, "run", unexpected)
    monkeypatch.setattr(work_command, "run", unexpected)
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


def test_the_example_config_file_states_the_defaults(tmp_path: Path) -> None:
    example = tmp_path / "config.toml"
    source = Path(__file__).parents[1] / "config.example.toml"
    example.write_text(source.read_text(encoding="utf-8"), encoding="utf-8")

    empty = tmp_path / "empty.toml"
    empty.write_text("", encoding="utf-8")

    assert load_config(example, required=True) == load_config(empty, required=True)
    assert replace(load_config(empty, required=True), toolchains={}) == Config()


def test_open_pull_requests_are_limited_to_five_unless_configured(
    config_file: Path,
) -> None:
    config_file.write_text("", encoding="utf-8")
    assert settings.max_open_pull_requests() == 5

    config_file.write_text("[github]\nmax_open_pull_requests = 9\n", encoding="utf-8")
    assert settings.max_open_pull_requests() == 9


def test_allowed_images_are_read_from_the_toolchains_table(config_file: Path) -> None:
    config_file.write_text(
        '[toolchains]\nallowed_images = ["ghcr.io/acme/*"]\n'
        '[toolchains.go]\nimage = "mirror.local/go:{version}"\n',
        encoding="utf-8",
    )

    loaded = settings.config()

    assert loaded.allowed_images == ("ghcr.io/acme/*",)
    assert loaded.toolchains["go"].configured
    assert not loaded.toolchains["node"].configured


def test_allowed_images_must_be_a_list_of_strings(config_file: Path) -> None:
    config_file.write_text('[toolchains]\nallowed_images = "*"\n', encoding="utf-8")

    with pytest.raises(ConfigError, match="allowed_images"):
        settings.config()


def test_the_github_keys_the_file_sets_are_known(config_file: Path) -> None:
    config_file.write_text('[github]\ndraft = "never"\n', encoding="utf-8")

    assert settings.config().github.given == frozenset({"draft"})


def test_the_sandbox_runtime_is_unset_unless_the_file_names_one(
    config_file: Path,
) -> None:
    assert settings.sandbox_runtime() is None

    config_file.write_text('[sandbox]\nruntime = "runsc"\n', encoding="utf-8")
    assert settings.sandbox_runtime() == "runsc"


@pytest.mark.parametrize("value", ['""', "1", '["runsc"]'])
def test_a_sandbox_runtime_must_be_a_name_or_path(
    config_file: Path, value: str
) -> None:
    config_file.write_text(f"[sandbox]\nruntime = {value}\n", encoding="utf-8")

    with pytest.raises(ConfigError, match=r"\[sandbox\] needs `runtime`"):
        settings.config()
