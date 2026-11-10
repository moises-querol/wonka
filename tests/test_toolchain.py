from __future__ import annotations

import json
from pathlib import Path

import pytest
from helpers import configure, git

from wonka.toolchain import (
    GO,
    GO_DEFAULTS,
    GO_IMAGE,
    NODE,
    NODE_DEFAULTS,
    NODE_IMAGE,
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


def write_node_package(
    repository: Path,
    scripts: dict[str, str] | None = None,
    *,
    lock: bool = True,
    ignored: bool = True,
) -> None:
    """Make a Node clone: a git repository with a package.json and its lock."""
    git(repository, "init", "--quiet")
    if ignored:
        (repository / ".gitignore").write_text("node_modules/\n", encoding="utf-8")
    package = {"scripts": {"test": "jest"} if scripts is None else scripts}
    (repository / "package.json").write_text(json.dumps(package), encoding="utf-8")
    if lock:
        (repository / "package-lock.json").write_text("{}", encoding="utf-8")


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


def test_package_lock_without_uv_lock_or_go_mod_names_node(tmp_path: Path) -> None:
    (tmp_path / "package-lock.json").write_text("{}", encoding="utf-8")
    assert detect(tmp_path) == NODE

    write_go_module(tmp_path)
    assert detect(tmp_path) == GO


def test_node_uses_its_image_and_tests_offline_under_ci(tmp_path: Path) -> None:
    write_node_package(tmp_path)
    configure('[sandbox]\nimage = "localhost/wonka-python"\n')

    resolved = resolve(tmp_path, SLUG)

    assert resolved == NODE_DEFAULTS
    assert resolved.image == NODE_IMAGE
    assert (resolved.install, resolved.test) == ("npm ci", "npm test")
    assert resolved.test_variables == {"CI": "true"}
    assert resolved.lint == ()


def test_node_lints_with_npm_when_package_json_defines_lint(tmp_path: Path) -> None:
    write_node_package(tmp_path, {"test": "jest", "lint": "eslint ."})
    configure('[sandbox]\nimage = "localhost/wonka-python"\n')

    assert resolve(tmp_path, SLUG).lint == ("npm run lint",)


def test_a_toolchains_image_replaces_the_built_in_one(tmp_path: Path) -> None:
    write_node_package(tmp_path)
    configure(
        '[sandbox]\nimage = "localhost/wonka-python"\n'
        '[toolchains.node]\nimage = "registry.example.com/node:26"\n'
        '[toolchains.go]\nimage = "registry.example.com/golang:1.24"\n'
    )

    assert resolve(tmp_path, SLUG).image == "registry.example.com/node:26"
    (tmp_path / "go.mod").write_text("module x\n", encoding="utf-8")
    assert resolve(tmp_path, SLUG).image == "registry.example.com/golang:1.24"


def test_a_repository_image_wins_over_the_toolchains_image(tmp_path: Path) -> None:
    write_node_package(tmp_path)
    configure(
        '[sandbox]\nimage = "localhost/wonka-python"\n'
        '[toolchains.node]\nimage = "node:24"\n'
        '[repositories."acme/widgets"]\nimage = "node:22"\n'
    )

    assert resolve(tmp_path, SLUG).image == "node:22"


def test_node_without_a_sandbox_image_names_the_setting_it_needs(
    tmp_path: Path,
) -> None:
    write_node_package(tmp_path)

    with pytest.raises(ToolchainError, match=r"\[sandbox\] image"):
        resolve(tmp_path, SLUG)


def test_package_json_without_its_lock_names_the_repository_section(
    tmp_path: Path,
) -> None:
    write_node_package(tmp_path, lock=False)
    configure('[sandbox]\nimage = "localhost/wonka-python"\n')

    with pytest.raises(
        ToolchainError,
        match=r'package-lock\.json.*\[repositories\."acme/widgets"\]',
    ):
        resolve(tmp_path, SLUG)


def test_a_section_with_commands_runs_package_json_without_its_lock(
    tmp_path: Path,
) -> None:
    write_node_package(tmp_path, lock=False)
    configure(
        '[sandbox]\nimage = "localhost/node-pnpm"\n'
        '[repositories."acme/widgets"]\n'
        'install = "pnpm install --frozen-lockfile"\ntest = "pnpm test"\n'
    )

    resolved = resolve(tmp_path, SLUG)

    assert (resolved.install, resolved.test) == (
        "pnpm install --frozen-lockfile",
        "pnpm test",
    )


def test_node_without_a_test_script_names_what_to_fix(tmp_path: Path) -> None:
    write_node_package(tmp_path, {"build": "tsc"})
    configure('[sandbox]\nimage = "localhost/wonka-python"\n')

    with pytest.raises(ToolchainError, match="no test script"):
        resolve(tmp_path, SLUG)


def test_a_section_test_command_needs_no_test_script(tmp_path: Path) -> None:
    write_node_package(tmp_path, {"build": "tsc"})
    configure(
        '[sandbox]\nimage = "localhost/wonka-python"\n'
        '[repositories."acme/widgets"]\ntest = "npx vitest run"\n'
    )

    assert resolve(tmp_path, SLUG).test == "npx vitest run"


def test_node_modules_that_git_would_commit_stop_the_repository(
    tmp_path: Path,
) -> None:
    write_node_package(tmp_path, ignored=False)
    configure('[sandbox]\nimage = "localhost/wonka-python"\n')

    with pytest.raises(ToolchainError, match="does not ignore node_modules"):
        resolve(tmp_path, SLUG)
