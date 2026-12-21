from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path

import pytest
from helpers import (
    GO_DEFAULTS,
    GO_IMAGE,
    NODE_DEFAULTS,
    NODE_IMAGE,
    PYTHON_DEFAULTS,
    PYTHON_IMAGE,
    configure,
    git,
)

from wonka.toolchain import (
    CUSTOM,
    GO,
    NODE,
    PYTHON,
    Toolchain,
    ToolchainError,
    detect,
    in_folder,
    resolve,
    subfolders,
    uncovered,
)

SLUG = "acme/widgets"


def only(repository: Path) -> Toolchain:
    """Return the repository's one toolchain."""
    (toolchain,) = resolve(repository, SLUG)
    return toolchain


def write_go_module(repository: Path) -> None:
    (repository / "go.mod").write_text("module example.com/widgets\n", encoding="utf-8")


def write_node_package(
    repository: Path,
    scripts: dict[str, str] | None = None,
    *,
    lock: bool = True,
    ignored: bool = True,
    init: bool = True,
) -> None:
    """Make a Node clone: a git repository with a package.json and its lock.

    Without `init`, it is a folder of a clone made separately.
    """
    if init:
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

    assert only(tmp_path) == PYTHON_DEFAULTS


def test_python_runs_in_the_sandbox_image_when_one_is_set(tmp_path: Path) -> None:
    (tmp_path / "uv.lock").write_text("version = 1\n", encoding="utf-8")
    configure('[toolchains.python]\nimage = "localhost/wonka-python"\n')

    assert only(tmp_path).image == "localhost/wonka-python"


def test_go_and_node_need_no_image_setting(tmp_path: Path) -> None:
    write_node_package(tmp_path)
    assert only(tmp_path).image == NODE_IMAGE

    write_go_module(tmp_path)
    assert only(tmp_path).image == GO_IMAGE


def test_python_without_an_image_setting_runs_in_astrals_uv_image(
    tmp_path: Path,
) -> None:
    (tmp_path / "uv.lock").write_text("version = 1\n", encoding="utf-8")
    configure('[toolchains.node]\nimage = "node:24"\n')

    assert only(tmp_path).image == PYTHON_IMAGE


def test_go_uses_the_go_image_and_tests_offline(tmp_path: Path) -> None:
    write_go_module(tmp_path)

    resolved = only(tmp_path)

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

    assert only(tmp_path) == Toolchain(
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
        '[repositories."acme/widgets"]\nimage = "localhost/base"\n'
        'install = "make deps"\ntest = "make test"\n'
    )

    resolved = only(tmp_path)

    assert (resolved.image, resolved.install, resolved.test) == (
        "localhost/base",
        "make deps",
        "make test",
    )
    assert resolved.runs_pytest is False


def test_a_section_without_both_commands_names_no_toolchain(tmp_path: Path) -> None:
    configure(
        '[toolchains.python]\nimage = "localhost/base"\n'
        '[repositories."acme/widgets"]\ntest = "make test"\n'
    )

    with pytest.raises(ToolchainError, match="Set install, test, and image"):
        resolve(tmp_path, SLUG)


def test_a_named_toolchain_without_an_image_names_the_setting(tmp_path: Path) -> None:
    configure(
        '[toolchains.python]\nimage = "localhost/base"\n'
        '[repositories."acme/widgets"]\ninstall = "a"\ntest = "b"\n'
    )

    with pytest.raises(ToolchainError, match="set image there too"):
        resolve(tmp_path, SLUG)


def test_a_repository_section_leaves_the_fields_it_does_not_set(
    tmp_path: Path,
) -> None:
    (tmp_path / "uv.lock").write_text("version = 1\n", encoding="utf-8")
    configure('[repositories."acme/widgets"]\ntest = "make test"\n')

    resolved = only(tmp_path)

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

    resolved = only(tmp_path)

    assert resolved == NODE_DEFAULTS
    assert resolved.image == NODE_IMAGE
    assert (resolved.install, resolved.test) == ("npm ci", "npm test")
    assert resolved.test_variables == {"CI": "true"}
    assert resolved.lint == ()


def test_node_lints_with_npm_when_package_json_defines_lint(tmp_path: Path) -> None:
    write_node_package(tmp_path, {"test": "jest", "lint": "eslint ."})

    assert only(tmp_path).lint == ("npm run lint",)


# The root tsconfig.json of a Vite app: its projects are only references.
SOLUTION_TSCONFIG = """{
  // Checked by tsc -b.
  "files": [],
  "references": [{ "path": "./tsconfig.app.json" }]
}
"""


def write_tsconfig(folder: Path, text: str = '{"include": ["src"]}') -> None:
    (folder / "tsconfig.json").write_text(text, encoding="utf-8")


def test_node_with_a_tsconfig_runs_its_typecheck_script(tmp_path: Path) -> None:
    write_node_package(tmp_path, {"test": "vitest run", "typecheck": "tsc -b"})
    write_tsconfig(tmp_path)

    resolved = only(tmp_path)

    assert resolved.typecheck == "npm run typecheck"
    assert resolved.checks == ("npm test", "npm run typecheck")


def test_node_with_a_tsconfig_and_no_typecheck_script_runs_the_local_compiler(
    tmp_path: Path,
) -> None:
    write_node_package(tmp_path)
    write_tsconfig(tmp_path)

    assert only(tmp_path).typecheck == "npx --no-install tsc --noEmit"


def test_a_tsconfig_with_project_references_is_checked_in_build_mode(
    tmp_path: Path,
) -> None:
    write_node_package(tmp_path)
    write_tsconfig(tmp_path, SOLUTION_TSCONFIG)

    assert only(tmp_path).typecheck == "npx --no-install tsc -b --noEmit"


def test_node_without_a_tsconfig_is_not_type_checked(tmp_path: Path) -> None:
    write_node_package(tmp_path, {"test": "jest", "typecheck": "tsc"})

    resolved = only(tmp_path)

    assert resolved.typecheck is None
    assert resolved.checks == ("npm test",)


def test_a_node_folder_with_a_tsconfig_is_type_checked_in_it(tmp_path: Path) -> None:
    write_python_with_web(tmp_path, {"test": "vitest run"})
    write_tsconfig(tmp_path / "web", SOLUTION_TSCONFIG)

    root, web = resolve(tmp_path, SLUG)

    assert root.typecheck is None
    assert web.typecheck == "npx --no-install tsc -b --noEmit"


def test_a_toolchains_image_replaces_the_built_in_one(tmp_path: Path) -> None:
    write_node_package(tmp_path)
    configure(
        '[toolchains.python]\nimage = "localhost/wonka-python"\n'
        '[toolchains.node]\nimage = "registry.example.com/node:26"\n'
        '[toolchains.go]\nimage = "registry.example.com/golang:1.24"\n'
    )

    assert only(tmp_path).image == "registry.example.com/node:26"
    (tmp_path / "go.mod").write_text("module x\n", encoding="utf-8")
    assert only(tmp_path).image == "registry.example.com/golang:1.24"


def test_a_repository_image_wins_over_the_toolchains_image(tmp_path: Path) -> None:
    write_node_package(tmp_path)
    configure(
        '[toolchains.python]\nimage = "localhost/wonka-python"\n'
        '[toolchains.node]\nimage = "node:24"\n'
        '[repositories."acme/widgets"]\nimage = "node:22"\n'
    )

    assert only(tmp_path).image == "node:22"


def test_package_json_without_its_lock_names_the_repository_section(
    tmp_path: Path,
) -> None:
    write_node_package(tmp_path, lock=False)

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
        '[repositories."acme/widgets"]\nimage = "localhost/node-pnpm"\n'
        'install = "pnpm install --frozen-lockfile"\ntest = "pnpm test"\n'
    )

    resolved = only(tmp_path)

    assert (resolved.image, resolved.install, resolved.test) == (
        "localhost/node-pnpm",
        "pnpm install --frozen-lockfile",
        "pnpm test",
    )


def test_node_without_a_test_script_names_what_to_fix(tmp_path: Path) -> None:
    write_node_package(tmp_path, {"build": "tsc"})

    with pytest.raises(ToolchainError, match="no test script"):
        resolve(tmp_path, SLUG)


def test_a_section_test_command_needs_no_test_script(tmp_path: Path) -> None:
    write_node_package(tmp_path, {"build": "tsc"})
    configure('[repositories."acme/widgets"]\ntest = "npx vitest run"\n')

    assert only(tmp_path).test == "npx vitest run"


def test_node_modules_that_git_would_commit_stop_the_repository(
    tmp_path: Path,
) -> None:
    write_node_package(tmp_path, ignored=False)

    with pytest.raises(ToolchainError, match="does not ignore node_modules"):
        resolve(tmp_path, SLUG)


def write_python_with_web(
    repository: Path, scripts: dict[str, str] | None = None
) -> None:
    """Make a Python clone with a Node app in `web/`."""
    (repository / "uv.lock").write_text("version = 1\n", encoding="utf-8")
    (repository / "web").mkdir()
    write_node_package(repository / "web", scripts, init=False)
    git(repository, "init", "--quiet")


def test_a_top_level_folder_with_a_lock_file_adds_its_toolchain(
    tmp_path: Path,
) -> None:
    write_python_with_web(tmp_path, {"test": "vitest run", "lint": "eslint ."})

    root, web = resolve(tmp_path, SLUG)

    assert root == PYTHON_DEFAULTS
    assert web.name == NODE
    assert web.folder == "web"
    assert web.test == "npm test"
    assert web.lint == ("npm run lint",)
    assert web.directory(tmp_path) == tmp_path / "web"


def test_a_node_folder_without_a_test_script_is_installed_but_not_tested(
    tmp_path: Path,
) -> None:
    write_python_with_web(tmp_path, {"lint": "eslint ."})

    _, web = resolve(tmp_path, SLUG)

    assert web.test is None
    assert web.install == "npm ci"
    assert web.lint == ("npm run lint",)


def test_a_repository_whose_only_folder_has_a_toolchain_works_in_it(
    tmp_path: Path,
) -> None:
    (tmp_path / "web").mkdir()
    write_node_package(tmp_path / "web", init=False)
    git(tmp_path, "init", "--quiet")

    (web,) = resolve(tmp_path, SLUG)

    assert web.folder == "web"
    assert web.test == "npm test"


def test_no_toolchain_with_tests_stops_with_the_folder_to_fix(tmp_path: Path) -> None:
    (tmp_path / "web").mkdir()
    write_node_package(tmp_path / "web", {"build": "vite build"}, init=False)
    git(tmp_path, "init", "--quiet")

    with pytest.raises(ToolchainError, match=r"acme/widgets's web/package\.json"):
        resolve(tmp_path, SLUG)


def test_ignored_hidden_and_deeper_folders_are_not_looked_in(tmp_path: Path) -> None:
    (tmp_path / "uv.lock").write_text("version = 1\n", encoding="utf-8")
    for folder in ("vendor", ".tools", "apps/web"):
        (tmp_path / folder).mkdir(parents=True)
        write_node_package(tmp_path / folder, init=False)
    git(tmp_path, "init", "--quiet")
    (tmp_path / ".gitignore").write_text("vendor/\n", encoding="utf-8")

    assert resolve(tmp_path, SLUG) == (PYTHON_DEFAULTS,)


def test_the_sections_folders_replace_the_top_level_ones(tmp_path: Path) -> None:
    (tmp_path / "uv.lock").write_text("version = 1\n", encoding="utf-8")
    for folder in ("web", "apps/site"):
        (tmp_path / folder).mkdir(parents=True)
        write_node_package(tmp_path / folder, init=False)
    git(tmp_path, "init", "--quiet")
    configure('[repositories."acme/widgets"]\nfolders = ["apps/site"]\n')

    _, site = resolve(tmp_path, SLUG)

    assert site.folder == "apps/site"


def test_a_node_folder_must_ignore_its_node_modules(tmp_path: Path) -> None:
    (tmp_path / "uv.lock").write_text("version = 1\n", encoding="utf-8")
    (tmp_path / "web").mkdir()
    write_node_package(tmp_path / "web", ignored=False, init=False)
    git(tmp_path, "init", "--quiet")

    with pytest.raises(ToolchainError, match=r"does not ignore web/node_modules"):
        resolve(tmp_path, SLUG)


def test_the_section_overrides_only_the_roots_toolchain(tmp_path: Path) -> None:
    write_python_with_web(tmp_path)
    configure('[repositories."acme/widgets"]\ntest = "make test"\n')

    root, web = resolve(tmp_path, SLUG)

    assert root.test == "make test"
    assert web.test == "npm test"


def test_subfolders_reads_the_toolchains_of_a_branchs_file_list() -> None:
    paths = [
        "uv.lock",
        "web/package-lock.json",
        "web/package.json",
        "api/go.mod",
        "docs/index.md",
        ".github/package-lock.json",
        "apps/site/package-lock.json",
    ]

    assert subfolders(paths) == {"api": GO, "web": NODE}
    assert subfolders(paths, ("apps/site",)) == {"apps/site": NODE}


def test_in_folder_finds_the_toolchain_or_names_the_folders_that_have_one() -> None:
    web = replace(NODE_DEFAULTS, folder="web")

    assert in_folder((PYTHON_DEFAULTS, web), "web/") == web
    assert in_folder((PYTHON_DEFAULTS, web), ".") == PYTHON_DEFAULTS
    with pytest.raises(ValueError, match=r"these folders have one: `\.`, `web`"):
        in_folder((PYTHON_DEFAULTS, web), "api")


@pytest.mark.parametrize(
    ("languages", "kinds", "missing"),
    [
        ({"Python": 70, "TypeScript": 30}, {PYTHON}, ["TypeScript"]),
        ({"Python": 70, "TypeScript": 30}, {PYTHON, NODE}, []),
        ({"Python": 95, "JavaScript": 5}, {PYTHON}, []),
        ({"Python": 50, "Rust": 50}, {PYTHON}, ["Rust"]),
        ({"Python": 50, "Elixir": 50}, {PYTHON}, []),
        ({"Python": 50, "Go": 50}, {CUSTOM}, []),
        ({}, {PYTHON}, []),
    ],
)
def test_uncovered_names_a_large_language_no_toolchain_runs(
    languages: dict[str, int], kinds: set[str], missing: list[str]
) -> None:
    assert uncovered(languages, kinds) == missing
