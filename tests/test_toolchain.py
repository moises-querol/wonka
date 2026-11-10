from __future__ import annotations

from pathlib import Path

import pytest
from helpers import configure

from wonka.toolchain import (
    GO,
    GO_DEFAULTS,
    GO_IMAGE,
    PYTHON,
    PYTHON_DEFAULTS,
    Toolchain,
    ToolchainError,
    detect,
    resolve,
)

SLUG = "acme/widgets"


def write_go_module(repository: Path) -> None:
    (repository / "go.mod").write_text("module example.com/widgets\n", encoding="utf-8")


def test_uv_lock_names_python_even_with_a_go_module(tmp_path: Path) -> None:
    (tmp_path / "uv.lock").write_text("version = 1\n", encoding="utf-8")
    write_go_module(tmp_path)

    assert detect(tmp_path) == PYTHON


def test_go_mod_without_a_uv_lock_names_go(tmp_path: Path) -> None:
    write_go_module(tmp_path)

    assert detect(tmp_path) == GO


def test_a_repository_with_no_lock_file_names_none(tmp_path: Path) -> None:
    assert detect(tmp_path) is None


def test_a_repository_with_neither_file_names_the_setting_it_needs(
    tmp_path: Path,
) -> None:
    with pytest.raises(ToolchainError, match=r'\[repositories\."acme/widgets"\]'):
        resolve(tmp_path, SLUG)


def test_python_uses_its_default_commands(tmp_path: Path) -> None:
    (tmp_path / "uv.lock").write_text("version = 1\n", encoding="utf-8")

    assert resolve(tmp_path, SLUG) == PYTHON_DEFAULTS


def test_python_runs_in_the_sandbox_image_when_one_is_set(tmp_path: Path) -> None:
    (tmp_path / "uv.lock").write_text("version = 1\n", encoding="utf-8")
    configure('[sandbox]\nimage = "localhost/wonka-python"\n')

    assert resolve(tmp_path, SLUG).image == "localhost/wonka-python"


def test_go_without_a_sandbox_image_names_the_setting_it_needs(
    tmp_path: Path,
) -> None:
    write_go_module(tmp_path)

    with pytest.raises(ToolchainError, match=r"\[sandbox\] image"):
        resolve(tmp_path, SLUG)


def test_go_uses_the_go_image_and_tests_offline(tmp_path: Path) -> None:
    write_go_module(tmp_path)
    configure(f'[sandbox]\nimage = "{GO_IMAGE}"\n')

    resolved = resolve(tmp_path, SLUG)

    assert resolved == GO_DEFAULTS
    assert resolved.test_variables == {
        "GOFLAGS": "-mod=mod",
        "GOPROXY": "off",
        "GOTOOLCHAIN": "local",
    }


def test_a_repository_section_overrides_every_detected_field(tmp_path: Path) -> None:
    (tmp_path / "uv.lock").write_text("version = 1\n", encoding="utf-8")
    configure(
        '[repositories."acme/widgets"]\n'
        'image = "localhost/custom"\n'
        'install = "make install"\n'
        'test = "make test"\n'
        'lint = ["make lint", "make typecheck"]\n'
    )

    assert resolve(tmp_path, SLUG) == Toolchain(
        name=PYTHON,
        image="localhost/custom",
        install="make install",
        test="make test",
        lint=("make lint", "make typecheck"),
    )


def test_a_section_names_the_toolchain_of_a_repository_with_neither_file(
    tmp_path: Path,
) -> None:
    configure(
        '[sandbox]\nimage = "localhost/base"\n'
        '[repositories."acme/widgets"]\ninstall = "make deps"\ntest = "make test"\n'
    )

    resolved = resolve(tmp_path, SLUG)

    assert (resolved.image, resolved.install, resolved.test) == (
        "localhost/base",
        "make deps",
        "make test",
    )
    assert resolved.runs_pytest is False


def test_a_section_without_both_commands_names_no_toolchain(tmp_path: Path) -> None:
    configure(
        '[sandbox]\nimage = "localhost/base"\n'
        '[repositories."acme/widgets"]\ntest = "make test"\n'
    )

    with pytest.raises(ToolchainError, match="set install and test"):
        resolve(tmp_path, SLUG)


def test_a_named_toolchain_without_a_sandbox_names_the_setting(tmp_path: Path) -> None:
    configure('[repositories."acme/widgets"]\ninstall = "a"\ntest = "b"\n')

    with pytest.raises(ToolchainError, match=r"\[sandbox\] image"):
        resolve(tmp_path, SLUG)


def test_a_repository_section_leaves_the_fields_it_does_not_set(
    tmp_path: Path,
) -> None:
    (tmp_path / "uv.lock").write_text("version = 1\n", encoding="utf-8")
    configure('[repositories."acme/widgets"]\ntest = "make test"\n')

    resolved = resolve(tmp_path, SLUG)

    assert (resolved.image, resolved.install, resolved.lint) == (
        PYTHON_DEFAULTS.image,
        PYTHON_DEFAULTS.install,
        PYTHON_DEFAULTS.lint,
    )
    assert resolved.test == "make test"
