"""Tests for `wonka setup`: guided first-run configuration."""

from __future__ import annotations

import getpass
import io
import os
from pathlib import Path

import pytest
from answers import lines, scripted
from fake_github import FakeGH
from helpers import printed
from prompt_toolkit.input import create_pipe_input
from prompt_toolkit.output import DummyOutput

from wonka import cli
from wonka.config_file import load_config
from wonka.git import GitError, GitHubHost
from wonka.providers import builtin_providers
from wonka.setup import command as setup
from wonka.setup.prompts import Menus, Option

NEXT_COMMAND = "Next: wonka plan <owner>/<repository>#<number>"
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


def test_the_next_command_names_no_github_com_issue_on_an_enterprise_host(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    home_config: Path,
) -> None:
    scripted(monkeypatch, answers=["", "ollama", "", "", "", "", "", "no"])
    assert cli.main(["setup"]) == 0
    home_config.write_text(
        home_config.read_text(encoding="utf-8").replace(
            'url = "https://github.com"', 'url = "https://ghe.example.com"'
        ),
        encoding="utf-8",
    )
    capsys.readouterr()
    monkeypatch.setattr(setup.doctor, "model_probes", lambda checklist, models: None)
    scripted(monkeypatch, answers=["", "", "", "", "", "", "yes"])

    assert cli.main(["setup"]) == 0

    assert printed(capsys.readouterr().out)[-1] == NEXT_COMMAND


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
        line.strip() for line in output[output.index("Setup will write:") + 1 :][:4]
    ]
    assert review == [
        f"{home_config}: default = "
        '"anthropic:claude-opus-5-5", label = "widgets", draft = "until-green"',
        f"{home_config.parent / 'profiles' / 'example.toml'}: the profiles example",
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
    assert output[-1] == NEXT_COMMAND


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


@pytest.mark.parametrize("interactive", [True, False])
def test_setup_says_where_profiles_give_roles_their_own_model(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    home_config: Path,
    interactive: bool,
) -> None:
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-secret")
    scripted(
        monkeypatch,
        answers=["", "anthropic", "", "", "widgets", "", "", "no"]
        if interactive
        else [],
        secrets=[""],
    )

    assert cli.main(["setup"] if interactive else NON_INTERACTIVE) == 0

    folder = home_config.parent / "profiles"
    output = printed(capsys.readouterr().out)
    start = output.index(
        "Every role runs anthropic:claude-opus-5-5 unless [roles] names another."
    )
    assert output[start + 1 : start + 3] == [
        f"Profiles in {folder}, named in [roles], give a role its own model",
        f"and tuning; {folder / 'example.toml'} shows how.",
    ]


# Signs in, provider, model, drafts, label, repositories, confirm, model probe.
FIRST_RUN = ["", "anthropic", "", "", "widgets", "", "", "no"]
# The same answers again: with nothing to change, setup asks no confirmation.
SAME_AGAIN = ["", "anthropic", "", "", "widgets", "", "no"]


def test_setup_again_with_nothing_to_change_adds_a_missing_profiles_folder(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    home_config: Path,
) -> None:
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-secret")
    scripted(monkeypatch, answers=FIRST_RUN, secrets=[""])
    assert cli.main(["setup"]) == 0
    example = home_config.parent / "profiles" / "example.toml"
    example.unlink()
    example.parent.rmdir()
    capsys.readouterr()

    questions = scripted(monkeypatch, answers=FIRST_RUN, secrets=[""])
    assert cli.main(["setup"]) == 0

    output = printed(capsys.readouterr().out)
    review = output[output.index("Setup will write:") + 1].strip()
    assert review == f"{example}: the profiles example"
    assert "Write these changes? [yes/no] [yes]: " in questions
    assert example.is_file()
    assert any(line.startswith("Every role runs ") for line in output)


def test_setup_with_nothing_to_change_still_says_where_profiles_go(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    home_config: Path,
) -> None:
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-secret")
    scripted(monkeypatch, answers=FIRST_RUN, secrets=[""])
    assert cli.main(["setup"]) == 0
    capsys.readouterr()

    scripted(monkeypatch, answers=SAME_AGAIN, secrets=[""])
    assert cli.main(["setup"]) == 0

    output = printed(capsys.readouterr().out)
    assert "Nothing to change: the files already hold these answers." in output
    assert any(line.startswith("Every role runs ") for line in output)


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
    monkeypatch.setattr("wonka.plan.command.run", lambda args: 0)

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
    monkeypatch.setattr("wonka.plan.command.run", lambda args: 0)

    assert cli.main(["plan", "https://github.com/acme/widgets/issues/42"]) == 0

    assert os.environ["MOONSHOT_API_KEY"] == "home"
    assert "GH_TOKEN" not in os.environ


def test_a_command_offers_setup_on_a_terminal_then_goes_on(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("OPENAI_API_KEY")
    monkeypatch.setattr("wonka.setup.prompts.terminal", lambda: True)
    planned: list[str] = []
    monkeypatch.setattr(
        "wonka.plan.command.run", lambda args: planned.append(args.issue) or 0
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
    monkeypatch.setattr("wonka.setup.prompts.terminal", lambda: False)

    with pytest.raises(SystemExit, match="2"):
        cli.main(["plan", "https://github.com/acme/widgets/issues/42"])

    assert "OPENAI_API_KEY is required" in capsys.readouterr().err


OLLAMA = ["", "ollama", "qwen3", "always", "wonka", "", ""]
BASH_COMPLETION = Path(".local/share/bash-completion/completions/wonka")


def test_setup_installs_tab_completion_for_the_login_shell_without_asking(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("SHELL", "/bin/bash")
    questions = scripted(monkeypatch, answers=[*OLLAMA, "no"])

    assert cli.main(["setup"]) == 0

    assert not any("Tab completion" in q for q in questions)
    installed = tmp_path / "home" / BASH_COMPLETION
    assert "complete -F _wonka wonka" in installed.read_text()


def test_setup_installs_zsh_completion_in_zfunc(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("SHELL", "/bin/zsh")
    scripted(monkeypatch, answers=[*OLLAMA, "no"])

    assert cli.main(["setup"]) == 0

    assert (tmp_path / "home" / ".zfunc" / "_wonka").is_file()
