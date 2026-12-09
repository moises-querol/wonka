from __future__ import annotations

import argparse
import shutil
import subprocess
from pathlib import Path

import pytest

from wonka import cli, completion
from wonka.cli import COMMANDS
from wonka.models import builtin_providers
from wonka.setup import command as setup_command


def _script(shell: str, capsys: pytest.CaptureFixture[str]) -> str:
    assert cli.main(["completion", shell]) == 0
    return capsys.readouterr().out


def _complete(script: Path, *words: str) -> list[str]:
    """What bash offers after `words`, the last one being the word under Tab."""
    result = subprocess.run(
        [
            "bash",
            "-c",
            'source "$1"; shift; COMP_WORDS=("$@"); '
            "COMP_CWORD=$((${#COMP_WORDS[@]} - 1)); _wonka; "
            'printf "%s\\n" "${COMPREPLY[@]}"',
            "_",
            str(script),
            "wonka",
            *words,
        ],
        capture_output=True,
        text=True,
        check=True,
        timeout=30,
    )
    return result.stdout.split()


@pytest.fixture
def bash_script(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> Path:
    if not shutil.which("bash"):
        pytest.skip("bash is not installed")
    path = tmp_path / "wonka.bash"
    path.write_text(_script("bash", capsys))
    return path


@pytest.mark.parametrize("shell", completion.SHELLS)
def test_completion_prints_a_script_needing_no_config(
    shell: str,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("WONKA_MODEL", raising=False)

    script = _script(shell, capsys)

    assert "completion for wonka" in script
    code = [line for line in script.splitlines() if not line.startswith("#")]
    assert not [line for line in code if "python" in line]
    assert not [line for line in code if "(wonka" in line]


def test_completion_rejects_an_unknown_shell(
    capsys: pytest.CaptureFixture[str],
) -> None:
    with pytest.raises(SystemExit, match="2"):
        cli.main(["completion", "powershell"])

    err = capsys.readouterr().err
    assert "invalid choice: 'powershell'" in err
    assert "'bash', 'zsh', 'fish'" in err


def test_bash_completes_every_command(bash_script: Path) -> None:
    assert sorted(_complete(bash_script, "")) == sorted(COMMANDS)


def test_bash_completes_actions_flags_and_choices(bash_script: Path) -> None:
    assert _complete(bash_script, "db", "") == [
        "current",
        "history",
        "upgrade",
        "downgrade",
    ]
    assert _complete(bash_script, "db", "downgrade", "--") == [
        "--help",
        "--debug",
        "--workspace",
        "--yes",
    ]
    assert _complete(bash_script, "plan", "--p") == ["--profile"]
    assert _complete(bash_script, "setup", "--provider", "") == list(
        builtin_providers()
    )
    assert _complete(bash_script, "setup", "--draft", "") == list(
        setup_command.DRAFT_MODES
    )
    assert _complete(bash_script, "completion", "") == list(completion.SHELLS)


def test_bash_skips_flag_values_and_stops_at_the_sandbox_command(
    bash_script: Path,
) -> None:
    # "db" here is a milestone's name, not the db command.
    assert _complete(bash_script, "estimate", "--milestone", "db", "--w") == [
        "--workers"
    ]
    # A free value, and the sandbox command, leave Tab to the shell's files.
    assert _complete(bash_script, "estimate", "--milestone", "") == []
    assert _complete(bash_script, "sandbox", "o/r/1", "--", "") == []


def _toy_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="wonka")
    commands = parser.add_subparsers(dest="command")
    added = commands.add_parser("frobnicate", help="Frob it, isn't it?")
    added.add_argument("--level", choices=["low", "high"], help="how: much")
    added.add_argument("--quiet", action="store_true", help=argparse.SUPPRESS)
    return parser


@pytest.mark.parametrize("shell", completion.SHELLS)
def test_a_command_added_to_the_parser_reaches_every_script(shell: str) -> None:
    script = completion.script(_toy_parser(), shell)

    assert "frobnicate" in script
    assert "--level" in script or "-l level" in script
    assert "low high" in script
    assert "quiet" not in script


def test_zsh_and_fish_describe_commands_and_flags() -> None:
    zsh = completion.script(_toy_parser(), "zsh")
    fish = completion.script(_toy_parser(), "fish")

    assert "'frobnicate:Frob it, isn'\\''t it?'" in zsh
    assert "'--level:how: much'" in zsh
    assert "-f -a 'frobnicate' -d 'Frob it, isn\\'t it?'" in fish
    assert "-l level -x -a 'low high' -d 'how: much'" in fish


@pytest.mark.parametrize(
    ("shell", "check"),
    [("bash", ["bash", "-n"]), ("zsh", ["zsh", "-n"]), ("fish", ["fish", "-n"])],
)
def test_the_shell_accepts_its_script(
    shell: str, check: list[str], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    if not shutil.which(check[0]):
        pytest.skip(f"{check[0]} is not installed")
    path = tmp_path / f"wonka.{shell}"
    path.write_text(_script(shell, capsys))

    subprocess.run([*check, str(path)], check=True, timeout=30)


def test_fish_offers_no_files_where_only_fixed_values_fit() -> None:
    fish = completion.script(cli._parser(""), "fish")

    assert "complete -c wonka -n '__wonka_at \\'completion\\'' -f -a 'bash'" in fish


def test_install_writes_bash_and_fish_where_they_load_by_themselves(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("XDG_DATA_HOME", raising=False)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))

    assert cli.main(["completion", "bash", "--install"]) == 0
    assert cli.main(["completion", "fish", "--install"]) == 0
    capsys.readouterr()

    bash = tmp_path / ".local/share/bash-completion/completions/wonka"
    fish = tmp_path / "config/fish/completions/wonka.fish"
    assert bash.read_text() == _script("bash", capsys)
    assert fish.read_text() == _script("fish", capsys)


def test_install_again_rewrites_only_a_stale_script(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path))
    installed = tmp_path / "bash-completion/completions/wonka"
    installed.parent.mkdir(parents=True)
    installed.write_text("# from an older wonka\n")

    cli.main(["completion", "bash", "--install"])
    assert capsys.readouterr().out.startswith("Wrote Tab completion for bash")
    cli.main(["completion", "bash", "--install"])

    assert "is up to date" in capsys.readouterr().out
    assert "_wonka()" in installed.read_text()


def test_install_for_zsh_writes_to_zfunc_and_names_the_missing_fpath_line(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("ZDOTDIR", raising=False)

    assert cli.main(["completion", "zsh", "--install"]) == 0

    out = capsys.readouterr().out
    assert "Add `fpath+=(~/.zfunc)` to ~/.zshrc, before compinit" in out
    installed = (tmp_path / ".zfunc" / "_wonka").read_text()
    assert installed.startswith("#compdef wonka\n")


def test_install_for_zsh_skips_the_fpath_line_when_zshrc_names_zfunc(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("ZDOTDIR", str(tmp_path / "zsh"))
    (tmp_path / "zsh").mkdir()
    (tmp_path / "zsh" / ".zshrc").write_text("fpath+=(~/.zfunc)\ncompinit\n")

    assert cli.main(["completion", "zsh", "--install"]) == 0

    out = capsys.readouterr().out
    assert out.startswith("Wrote Tab completion for zsh")
    assert "fpath" not in out


def _shell_script(
    shell: str, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> Path:
    if not shutil.which(shell):
        pytest.skip(f"{shell} is not installed")
    path = tmp_path / f"wonka.{shell}"
    path.write_text(_script(shell, capsys))
    return path


def test_fish_completes_commands_actions_and_choices(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    script = _shell_script("fish", tmp_path, capsys)

    def complete(line: str) -> list[str]:
        result = subprocess.run(
            ["fish", "--no-config", "-c", f"source {script}; complete -C '{line}'"],
            capture_output=True,
            text=True,
            check=True,
            timeout=30,
        )
        return [row.split("\t")[0] for row in result.stdout.splitlines()]

    assert sorted(complete("wonka ")) == sorted(COMMANDS)
    assert sorted(complete("wonka db ")) == sorted(
        ["current", "history", "upgrade", "downgrade"]
    )
    assert sorted(complete("wonka setup --provider ")) == sorted(builtin_providers())
    assert complete("wonka estimate --milestone db --w") == ["--workers"]


def test_zsh_completes_commands_actions_and_choices(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    script = _shell_script("zsh", tmp_path, capsys)
    # zsh's completion system needs a terminal; stubs print what it was given.
    stubs = (
        "_describe() { local -a items=(${(P)${@[-1]}}); "
        "print -rl -- ${items%%:*}; }\n"
        "compadd() { shift; print -rl -- $@; }\n"
        "_files() { print -- FILES; }\n"
        "compdef() { :; }\n"
    )

    def complete(*words: str) -> list[str]:
        call = f"words=(wonka {' '.join(repr(w) for w in words)}); "
        call += f"CURRENT={len(words) + 1}; _wonka"
        result = subprocess.run(
            ["zsh", "-f", "-c", f"{stubs}source {script}\n{call}"],
            capture_output=True,
            text=True,
            check=True,
            timeout=30,
        )
        return result.stdout.split()

    assert sorted(complete("")) == sorted(COMMANDS)
    assert complete("db", "up") == ["current", "history", "upgrade", "downgrade"]
    assert complete("setup", "--draft", "") == list(setup_command.DRAFT_MODES)
    assert complete("sandbox", "o/r/1", "--", "") == ["FILES"]
