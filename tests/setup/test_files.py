"""The files setup writes: the config file, ~/.wonka/.env, and the examples."""

from __future__ import annotations

import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest
from answers import lines, scripted

from wonka import cli
from wonka.config_file import load_config
from wonka.setup import files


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
    for line in files.example(files.CONFIG_EXAMPLE).splitlines():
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

    example = files.example(files.ENV_EXAMPLE).splitlines()
    assert lines(home_env) == [
        "ANTHROPIC_API_KEY=sk-secret" if line == "ANTHROPIC_API_KEY=" else line
        for line in example
    ]
    assert home_env.stat().st_mode & 0o777 == 0o600
    assert "sk-secret" not in capsys.readouterr().out
    assert "sk-secret" not in home_config.read_text("utf-8")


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


@pytest.mark.skipif(shutil.which("uv") is None, reason="needs uv to build the wheel")
def test_the_wheel_ships_the_examples_and_units_in_the_package(tmp_path: Path) -> None:
    root = Path(__file__).parents[2]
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
        units = [f"deploy/{path.name}" for path in (root / "deploy").iterdir()]
        shipped = (files.CONFIG_EXAMPLE, files.ENV_EXAMPLE, files.PROFILES_EXAMPLE)
        for name in (*shipped, *units):
            packaged = archive.read(f"wonka/{name}").decode("utf-8")
            assert packaged == (root / name).read_text("utf-8")


def test_setup_creates_the_profiles_folder_with_the_example_beside_the_config(
    monkeypatch: pytest.MonkeyPatch, home_config: Path
) -> None:
    scripted(monkeypatch, answers=["", "ollama", "", "", "", "", "", "no"])

    assert cli.main(["setup"]) == 0

    example = home_config.parent / files.PROFILES_EXAMPLE
    assert example.read_text("utf-8") == files.example(files.PROFILES_EXAMPLE)
    assert load_config(home_config, required=True).profiles == {}


def test_setup_never_replaces_a_file_of_an_existing_profiles_folder(
    home_config: Path,
) -> None:
    folder = home_config.parent / "profiles"
    folder.mkdir(parents=True)
    (folder / "example.toml").write_text("# mine\n", encoding="utf-8")

    assert files.write_profiles_example(home_config) == folder

    assert [path.name for path in folder.iterdir()] == ["example.toml"]
    assert (folder / "example.toml").read_text("utf-8") == "# mine\n"
