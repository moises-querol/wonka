"""Tests for `wonka setup`: guided first-run configuration."""

from __future__ import annotations

import getpass
import io
import os
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest
from helpers import FakeGH, printed
from prompt_toolkit.input import create_pipe_input
from prompt_toolkit.output import DummyOutput

from wonka import cli
from wonka.config import load_config
from wonka.git import GitError, GitHubHost
from wonka.models import builtin_providers
from wonka.setup import command as setup
from wonka.setup.prompts import Menus, Option

NON_INTERACTIVE = [
    "setup",
    "--non-interactive",
    "--provider",
    "anthropic",
    "--model",
    "claude-opus-5-5",
    "--label",
    "widgets",
    "--draft",
    "always",
]


@pytest.fixture(autouse=True)
def home_setup(fake_gh: FakeGH, monkeypatch: pytest.MonkeyPatch) -> FakeGH:
    """Point setup at `~/.wonka/config.toml` and fake a signed-in `gh`."""
    monkeypatch.delenv("WONKA_CONFIG")
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    return fake_gh


@pytest.fixture
def home_env(tmp_path: Path) -> Path:
    return tmp_path / "home" / ".wonka" / ".env"


def scripted(
    monkeypatch: pytest.MonkeyPatch,
    answers: list[str],
    secrets: list[str] | None = None,
) -> list[str]:
    """Feed `answers` to `input()` and `secrets` to `getpass`; record prompts.

    A question left without an answer fails the test at that question.
    """
    questions: list[str] = []
    queue = list(answers)
    secret_queue = list(secrets or [])

    def ask(prompt: str) -> str:
        questions.append(prompt)
        if not queue:
            raise AssertionError(f"setup asked {prompt!r} with no scripted answer left")
        return queue.pop(0)

    def secret(prompt: str) -> str:
        questions.append(prompt)
        return secret_queue.pop(0) if secret_queue else ""

    monkeypatch.setattr("builtins.input", ask)
    monkeypatch.setattr(getpass, "getpass", secret)
    return questions


def lines(path: Path) -> list[str]:
    return path.read_text(encoding="utf-8").splitlines()


def test_setup_writes_config_from_the_example_keeping_every_other_line(
    monkeypatch: pytest.MonkeyPatch, home_config: Path
) -> None:
    scripted(
        monkeypatch,
        answers=["", "anthropic", "claude-opus-5-5", "always", "widgets", "", "", "no"],
        secrets=["sk-ant-secret"],
    )

    assert cli.main(["setup"]) == 0

    edits = {
        "# default =": (
            '# default = "opus-high"',
            'default = "anthropic:claude-opus-5-5"',
        ),
        "label =": ('"wonka"', '"widgets"'),
        "draft =": ('"until-green"', '"always"'),
    }
    expected = []
    for line in setup.example(setup.CONFIG_EXAMPLE).splitlines():
        edit = next((edits.pop(k) for k in list(edits) if line.startswith(k)), None)
        expected.append(line.replace(*edit, 1) if edit else line)
    assert lines(home_config) == expected
    loaded = load_config(home_config, required=True)
    assert loaded.roles["default"].model == "claude-opus-5-5"
    assert (loaded.github.label, loaded.github.draft) == ("widgets", "always")


def test_setup_writes_env_with_the_key_and_600_permissions(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    home_config: Path,
    home_env: Path,
) -> None:
    scripted(
        monkeypatch,
        answers=["", "anthropic", "", "", "", "", "", "no"],
        secrets=["sk-secret"],
    )

    assert cli.main(["setup"]) == 0

    example = setup.example(setup.ENV_EXAMPLE).splitlines()
    assert lines(home_env) == [
        "ANTHROPIC_API_KEY=sk-secret" if line == "ANTHROPIC_API_KEY=" else line
        for line in example
    ]
    assert home_env.stat().st_mode & 0o777 == 0o600
    assert "sk-secret" not in capsys.readouterr().out
    assert "sk-secret" not in home_config.read_text("utf-8")


def test_the_doctor_checks_after_setup_see_the_key_it_wrote(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    scripted(
        monkeypatch,
        answers=["", "anthropic", "", "", "", "", "", "no"],
        secrets=["sk-secret"],
    )

    assert cli.main(["setup"]) == 0

    output = capsys.readouterr().out
    assert "ANTHROPIC_API_KEY is set" in output
    assert "sk-secret" not in output


def test_ollama_asks_for_no_key(
    monkeypatch: pytest.MonkeyPatch, home_env: Path
) -> None:
    questions = scripted(
        monkeypatch, answers=["", "ollama", "qwen3", "always", "wonka", "", "", "no"]
    )

    assert cli.main(["setup"]) == 0

    assert not any("KEY" in question for question in questions)
    assert not home_env.exists()


def test_a_provider_is_chosen_by_number_and_a_wrong_answer_is_asked_again(
    monkeypatch: pytest.MonkeyPatch, home_config: Path
) -> None:
    ollama = str(list(builtin_providers()).index("ollama") + 1)
    scripted(
        monkeypatch,
        answers=["", "llama", ollama, "", "sometimes", "", "", "", "", "no"],
    )

    assert cli.main(["setup"]) == 0

    assert 'default = "ollama:qwen3"' in lines(home_config)


def test_every_built_in_provider_has_a_suggested_model() -> None:
    assert set(setup.SUGGESTED_MODELS) == set(builtin_providers())


def test_setup_runs_gh_auth_login_on_the_terminal_only_without_a_login(
    monkeypatch: pytest.MonkeyPatch, fake_gh: FakeGH
) -> None:
    fake_gh.auth_status = GitError("gh failed: not logged in")
    monkeypatch.delenv("GH_TOKEN", raising=False)
    scripted(monkeypatch, answers=["gh", "ollama", "", "", "", "", "", "no"])

    assert cli.main(["setup"]) == 0

    assert fake_gh.logins == [["gh", "auth", "login"]]


def test_setup_does_not_offer_gh_auth_login_with_a_login(
    monkeypatch: pytest.MonkeyPatch, fake_gh: FakeGH
) -> None:
    questions = scripted(monkeypatch, answers=["", "ollama", "", "", "", "", "", "no"])

    assert cli.main(["setup"]) == 0

    assert fake_gh.logins == []
    assert not any("gh auth login" in question for question in questions)


def test_setup_signs_in_and_creates_labels_on_the_configured_enterprise_host(
    monkeypatch: pytest.MonkeyPatch, fake_gh: FakeGH, home_config: Path
) -> None:
    scripted(monkeypatch, answers=["", "ollama", "", "", "", "", "", "no"])
    assert cli.main(["setup"]) == 0
    home_config.write_text(
        home_config.read_text(encoding="utf-8").replace(
            'url = "https://github.com"', 'url = "https://ghe.example.com"'
        ),
        encoding="utf-8",
    )
    fake_gh.auth_status = GitError("gh failed: not logged in")
    fake_gh.calls.clear()
    # A github.com token is no login on the Enterprise host.
    monkeypatch.setenv("GH_TOKEN", "ghp_dotcom")
    monkeypatch.delenv("GH_ENTERPRISE_TOKEN", raising=False)
    monkeypatch.delenv("GITHUB_ENTERPRISE_TOKEN", raising=False)
    scripted(monkeypatch, answers=["gh", "", "", "", "", "acme/widgets", "", "no"])

    assert cli.main(["setup"]) == 0

    assert ["gh", "auth", "status", "--hostname", "ghe.example.com"] in fake_gh.calls
    assert fake_gh.logins == [["gh", "auth", "login", "--hostname", "ghe.example.com"]]
    assert fake_gh.labels == [
        ["gh", "label", "create", "wonka", "--repo", "ghe.example.com/acme/widgets"]
    ]


def test_an_enterprise_token_is_a_login_on_an_enterprise_host(
    monkeypatch: pytest.MonkeyPatch, fake_gh: FakeGH
) -> None:
    fake_gh.auth_status = GitError("gh failed: not logged in")
    host = GitHubHost("https://ghe.example.com")
    monkeypatch.delenv("GH_ENTERPRISE_TOKEN", raising=False)
    monkeypatch.setenv("GITHUB_ENTERPRISE_TOKEN", "ghe_token")

    assert setup.github_login(host)

    monkeypatch.delenv("GITHUB_ENTERPRISE_TOKEN")
    assert not setup.github_login(host)


def test_setup_records_a_github_app_that_the_config_file_accepts(
    monkeypatch: pytest.MonkeyPatch, fake_gh: FakeGH, home_config: Path
) -> None:
    fake_gh.auth_status = GitError("gh failed: not logged in")
    monkeypatch.delenv("GH_TOKEN", raising=False)
    scripted(
        monkeypatch,
        answers=["app", "123", "/keys/app.pem", "ollama", "", "", "", "", "", "no"],
    )

    cli.main(["setup"])

    assert "app_id = 123" in lines(home_config)
    app = load_config(home_config, required=True).github.app
    assert app is not None
    assert (app.app_id, app.key_file) == ("123", Path("/keys/app.pem"))


def test_a_signed_in_user_can_still_choose_a_github_app(
    monkeypatch: pytest.MonkeyPatch, fake_gh: FakeGH, home_config: Path
) -> None:
    questions = scripted(
        monkeypatch,
        answers=["app", "123", "/keys/app.pem", "ollama", "", "", "", "", "", "no"],
    )

    cli.main(["setup"])

    assert fake_gh.logins == []
    assert "How Wonka signs in [gh]: " in questions
    app = load_config(home_config, required=True).github.app
    assert app is not None
    assert app.app_id == "123"


def test_choosing_the_gh_login_removes_the_configured_app(
    monkeypatch: pytest.MonkeyPatch, home_config: Path
) -> None:
    scripted(
        monkeypatch,
        answers=["app", "123", "/keys/app.pem", "ollama", "", "", "", "", "", "no"],
    )
    cli.main(["setup"])

    questions = scripted(monkeypatch, answers=["gh", "", "", "", "", "", "", "no"])
    cli.main(["setup"])

    assert "How Wonka signs in [app]: " in questions
    assert "# app_id = 123" in lines(home_config)
    assert load_config(home_config, required=True).github.app is None


def test_non_interactive_setup_keeps_the_configured_app(
    monkeypatch: pytest.MonkeyPatch, home_config: Path
) -> None:
    scripted(
        monkeypatch,
        answers=["app", "123", "/keys/app.pem", "ollama", "", "", "", "", "", "no"],
    )
    cli.main(["setup"])
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-first")

    cli.main(NON_INTERACTIVE)

    app = load_config(home_config, required=True).github.app
    assert app is not None
    assert app.app_id == "123"


def test_setup_again_shows_current_values_and_keeps_them_when_empty(
    monkeypatch: pytest.MonkeyPatch, home_config: Path
) -> None:
    scripted(
        monkeypatch, answers=["", "anthropic", "", "always", "widgets", "", "", "no"]
    )
    assert cli.main(["setup"]) == 0
    before = lines(home_config)

    questions = scripted(monkeypatch, answers=["", "", "", "", "", "", "no"])
    assert cli.main(["setup"]) == 0

    assert lines(home_config) == before
    assert "Provider [anthropic]: " in questions
    assert "Model [claude-opus-5-5]: " in questions
    assert "When pull requests stay drafts [always]: " in questions
    assert "Label of the issues `wonka work` takes [widgets]: " in questions


def test_setup_again_changes_only_the_answers_that_differ(
    monkeypatch: pytest.MonkeyPatch, home_config: Path
) -> None:
    home_config.parent.mkdir(parents=True)
    home_config.write_text(
        '# my notes\n[roles]\ndefault = "ollama:qwen3"\n\n[apply]\nmax_rounds = 9\n',
        encoding="utf-8",
    )
    scripted(monkeypatch, answers=["", "", "", "", "widgets", "", "yes", "no"])

    assert cli.main(["setup"]) == 0

    assert lines(home_config) == [
        "# my notes",
        "[roles]",
        'default = "ollama:qwen3"',
        "",
        "[apply]",
        "max_rounds = 9",
        "",
        "[github]",
        'label = "widgets"',
    ]


def test_setup_never_replaces_a_setting_or_env_entry_without_confirmation(
    monkeypatch: pytest.MonkeyPatch, home_config: Path, home_env: Path
) -> None:
    home_config.parent.mkdir(parents=True)
    home_config.write_text('[roles]\ndefault = "anthropic:claude-opus-5-5"\n')
    home_env.write_text("ANTHROPIC_API_KEY=old\n")
    scripted(
        monkeypatch,
        answers=["", "", "claude-opus-4", "", "", "", "no", "no"],
        secrets=["new"],
    )

    cli.main(["setup"])

    assert lines(home_config) == ["[roles]", 'default = "anthropic:claude-opus-5-5"']
    assert lines(home_env) == ["ANTHROPIC_API_KEY=old"]


def test_label_creation_runs_gh_label_create_and_accepts_an_existing_label(
    monkeypatch: pytest.MonkeyPatch,
    fake_gh: FakeGH,
    capsys: pytest.CaptureFixture[str],
) -> None:
    fake_gh.existing_labels.add("wonka")
    fake_gh.errors[("wonka", "acme/other")] = GitError("gh failed: HTTP 422")
    scripted(
        monkeypatch,
        answers=["", "ollama", "", "", "", "acme/widgets acme/other", "", "no"],
    )

    assert cli.main(["setup"]) == 0

    output = printed(capsys.readouterr().out)
    assert fake_gh.labels == [
        ["gh", "label", "create", "wonka", "--repo", "acme/widgets"],
        ["gh", "label", "create", "wonka", "--repo", "acme/other"],
    ]
    assert "Label wonka already exists on acme/widgets." in output
    assert "Could not create wonka on acme/other: gh failed: HTTP 422" in output


def test_setup_ends_with_the_doctor_checks(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    scripted(monkeypatch, answers=["", "ollama", "", "", "", "", "", "no"])

    assert cli.main(["setup"]) == 0

    output = printed(capsys.readouterr().out)
    assert any(line.startswith("[PASS] config file: valid:") for line in output)
    assert "[PASS] git installation: git version 1.2.3" in output
    assert any(line.endswith(" passed, 0 failed, 0 not verified") for line in output)


def test_setup_shows_every_change_before_writing_it(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    home_config: Path,
    home_env: Path,
) -> None:
    home_env.parent.mkdir(parents=True)
    home_env.write_text("ANTHROPIC_API_KEY=old\n")
    scripted(
        monkeypatch,
        answers=["", "anthropic", "", "", "widgets", "acme/widgets", "", "no"],
        secrets=["new"],
    )

    assert cli.main(["setup"]) == 0

    output = printed(capsys.readouterr().out)
    review = [
        line.strip() for line in output[output.index("Setup will write:") + 1 :][:3]
    ]
    assert review == [
        f"{home_config}: default = "
        '"anthropic:claude-opus-5-5", label = "widgets", draft = "until-green"',
        f"{home_env}: ANTHROPIC_API_KEY (replaces its current value)",
        "label widgets on acme/widgets",
    ]
    assert "new" not in "\n".join(output)


def test_ctrl_c_before_confirming_writes_nothing(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    fake_gh: FakeGH,
    home_config: Path,
    home_env: Path,
) -> None:
    answers = iter(["", "anthropic", "", ""])

    def ask(prompt: str) -> str:
        answer = next(answers, None)
        if answer is None:
            raise KeyboardInterrupt
        return answer

    monkeypatch.setattr("builtins.input", ask)
    monkeypatch.setattr(getpass, "getpass", lambda prompt: "sk-secret")

    assert cli.main(["setup"]) == 130

    assert "interrupted; nothing was written" in capsys.readouterr().err
    assert not home_config.exists()
    assert not home_env.exists()
    assert fake_gh.labels == []


def test_setup_offers_the_listed_repositories_for_the_label(
    monkeypatch: pytest.MonkeyPatch, fake_gh: FakeGH
) -> None:
    fake_gh.repositories = ["acme/widgets", "acme/gears"]
    scripted(monkeypatch, answers=["", "ollama", "", "", "", "2 acme/other", "", "no"])

    assert cli.main(["setup"]) == 0

    assert fake_gh.labels == [
        ["gh", "label", "create", "wonka", "--repo", "acme/gears"],
        ["gh", "label", "create", "wonka", "--repo", "acme/other"],
    ]


def test_the_key_question_says_whether_the_key_is_set(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-old")
    questions = scripted(
        monkeypatch, answers=["", "anthropic", "", "", "", "", "", "no"]
    )

    assert cli.main(["setup"]) == 0

    assert "ANTHROPIC_API_KEY (set; empty keeps it, hidden as you type): " in questions


def test_setup_checks_the_model_once_asked_then_names_the_next_command(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    probed: list[list[str]] = []
    monkeypatch.setattr(
        setup.doctor,
        "model_probes",
        lambda checklist, models: probed.append(
            sorted({model.label for model in models.values()})
        ),
    )
    scripted(monkeypatch, answers=["", "ollama", "", "", "", "", "", "yes"])

    assert cli.main(["setup"]) == 0

    assert probed == [["ollama:qwen3"]]
    output = printed(capsys.readouterr().out)
    assert output[-1] == (
        "Next: wonka plan https://github.com/<owner>/<repository>/issues/<number>"
    )


def test_menus_move_with_the_arrow_keys_and_accept_other_answers() -> None:
    with create_pipe_input() as pipe:
        menus = Menus(input=pipe, output=DummyOutput())
        pipe.send_text("\x1b[B\r")
        assert menus.select("Provider", [Option("a"), Option("b")], "a") == "b"

        # Tick the first repository, then Other, and type one more.
        pipe.send_text(" \x1b[B\x1b[B \r")
        pipe.send_text("acme/third\r")
        assert menus.choose_many(
            "Repositories", ["acme/one", "acme/two"], setup.REPOSITORY
        ) == ["acme/one", "acme/third"]


def test_non_interactive_writes_the_files_and_runs_again_without_prompting(
    monkeypatch: pytest.MonkeyPatch, home_config: Path, home_env: Path
) -> None:
    scripted(monkeypatch, answers=[])
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-first")
    assert cli.main(NON_INTERACTIVE) == 0

    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-second")
    assert cli.main([*NON_INTERACTIVE[:-1], "never"]) == 0

    written = lines(home_config)
    assert 'default = "anthropic:claude-opus-5-5"' in written
    assert any(line.startswith('label = "widgets"') for line in written)
    assert any(line.startswith('draft = "never"') for line in written)
    assert "ANTHROPIC_API_KEY=sk-second" in lines(home_env)


def test_non_interactive_exits_1_naming_each_missing_value(
    capsys: pytest.CaptureFixture[str], home_config: Path
) -> None:
    assert cli.main(["setup", "--non-interactive", "--provider", "anthropic"]) == 1

    assert capsys.readouterr().err == (
        "wonka setup: Missing values: --model, --label, --draft, ANTHROPIC_API_KEY.\n"
    )
    assert not home_config.exists()


def test_input_that_ends_early_exits_1_without_writing(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    home_config: Path,
) -> None:
    monkeypatch.setattr("sys.stdin", io.StringIO("ollama\n"))

    assert cli.main(["setup"]) == 1

    assert "Standard input ended before setup finished" in capsys.readouterr().err
    assert not home_config.exists()


def test_home_dotenv_is_read_after_the_nearer_one(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, home_env: Path
) -> None:
    home_env.parent.mkdir(parents=True)
    home_env.write_text("WONKA_MODEL=ollama:from-home\nMOONSHOT_API_KEY=home\n")
    (tmp_path / ".env").write_text("WONKA_MODEL=ollama:from-near\n")
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("MOONSHOT_API_KEY", raising=False)
    monkeypatch.setattr("wonka.cli.plan_command.run", lambda args: 0)

    assert cli.main(["plan", "https://github.com/acme/widgets/issues/42"]) == 0

    assert os.environ["WONKA_MODEL"] == "ollama:from-near"
    assert os.environ["MOONSHOT_API_KEY"] == "home"


def test_an_empty_entry_of_the_nearer_dotenv_does_not_hide_the_home_one(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, home_env: Path
) -> None:
    home_env.parent.mkdir(parents=True)
    home_env.write_text("MOONSHOT_API_KEY=home\nGH_TOKEN=\n")
    # A .env copied from .env.example leaves every key empty.
    (tmp_path / ".env").write_text("MOONSHOT_API_KEY=\n")
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("MOONSHOT_API_KEY", raising=False)
    monkeypatch.delenv("GH_TOKEN", raising=False)
    monkeypatch.setattr("wonka.cli.plan_command.run", lambda args: 0)

    assert cli.main(["plan", "https://github.com/acme/widgets/issues/42"]) == 0

    assert os.environ["MOONSHOT_API_KEY"] == "home"
    assert "GH_TOKEN" not in os.environ


def test_a_command_offers_setup_on_a_terminal_then_goes_on(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("OPENAI_API_KEY")
    monkeypatch.setattr("wonka.setup.command.terminal", lambda: True)
    planned: list[str] = []
    monkeypatch.setattr(
        "wonka.cli.plan_command.run", lambda args: planned.append(args.issue) or 0
    )
    scripted(
        monkeypatch,
        answers=["yes", "", "openai", "", "", "", "", "", "no"],
        secrets=["sk-o"],
    )

    assert cli.main(["plan", "https://github.com/acme/widgets/issues/42"]) == 0

    assert planned == ["https://github.com/acme/widgets/issues/42"]
    assert os.environ["OPENAI_API_KEY"] == "sk-o"


def test_a_command_without_a_terminal_fails_with_the_usual_error(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.delenv("OPENAI_API_KEY")
    monkeypatch.setattr("wonka.setup.command.terminal", lambda: False)

    with pytest.raises(SystemExit, match="2"):
        cli.main(["plan", "https://github.com/acme/widgets/issues/42"])

    assert "OPENAI_API_KEY is required" in capsys.readouterr().err


def test_install_sh_runs_setup_on_a_terminal_and_skips_it_otherwise() -> None:
    script = (Path(__file__).parent.parent / "install.sh").read_text("utf-8")
    assert 'if [ -t 0 ]; then\n    "$(uv tool dir --bin)/wonka" setup' in script


@pytest.mark.skipif(shutil.which("uv") is None, reason="needs uv to build the wheel")
def test_the_wheel_ships_both_examples_in_the_package(tmp_path: Path) -> None:
    root = Path(__file__).parent.parent
    subprocess.run(
        # Without isolation, this interpreter's hatchling builds it, not PyPI's.
        [
            "uv",
            "build",
            "--wheel",
            "--quiet",
            "--no-build-isolation",
            "--python",
            sys.executable,
            "--out-dir",
            str(tmp_path),
        ],
        cwd=root,
        check=True,
    )
    (wheel,) = tmp_path.glob("*.whl")

    with zipfile.ZipFile(wheel) as archive:
        for name in (setup.CONFIG_EXAMPLE, setup.ENV_EXAMPLE):
            packaged = archive.read(f"wonka/{name}").decode("utf-8")
            assert packaged == (root / name).read_text("utf-8")
