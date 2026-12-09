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
