"""Where a toolchain's image comes from: the shipped defaults, the config file,
and the version the repository declares."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from helpers import GO_IMAGE, NODE_IMAGE, PYTHON_IMAGE, configure, git

import wonka
from wonka.toolchain import (
    ToolchainError,
    folder_reader,
    go_version,
    node_version,
    resolve,
)

SLUG = "acme/widgets"


def image(repository: Path) -> str:
    """Return the image of the repository's one toolchain."""
    (toolchain,) = resolve(repository, SLUG)
    return toolchain.image


def write(folder: Path, name: str, text: str) -> None:
    (folder / name).write_text(text, encoding="utf-8")


def write_node(repository: Path, package: dict[str, object] | None = None) -> None:
    """Make a Node clone that ignores node_modules and has a test script."""
    git(repository, "init", "--quiet")
    write(repository, ".gitignore", "node_modules/\n")
    write(repository, "package-lock.json", "{}")
    write(
        repository,
        "package.json",
        json.dumps({"scripts": {"test": "jest"}, **(package or {})}),
    )


def test_no_module_names_an_image_or_a_registry() -> None:
    source = Path(wonka.__file__).parent
    named = [
        str(path.relative_to(source))
        for path in sorted(source.rglob("*.py"))
        if any(
            registry in path.read_text(encoding="utf-8")
            for registry in ("docker.io/", "ghcr.io/")
        )
    ]

    assert named == []


def test_with_no_config_file_each_toolchain_runs_its_shipped_image(
    tmp_path: Path,
) -> None:
    write(tmp_path, "uv.lock", "version = 1\n")
    assert image(tmp_path) == PYTHON_IMAGE

    (tmp_path / "uv.lock").unlink()
    write(tmp_path, "go.mod", "module x\n")
    assert image(tmp_path) == GO_IMAGE

    (tmp_path / "go.mod").unlink()
    write_node(tmp_path)
    assert image(tmp_path) == NODE_IMAGE


@pytest.mark.parametrize(
    ("module", "version"),
    [
        ("module x\n\ngo 1.24.2\n\ntoolchain go1.25.3\n", "1.25"),
        ("module x\n\ngo 1.24.2\n", "1.24"),
        ("module x\n\ngo 1.22\n", "1.22"),
        ("module x\n\ngo 1.24\n\ntoolchain default\n", "1.24"),
        ("module x\n", None),
    ],
)
def test_go_reads_its_version_from_go_mod(
    tmp_path: Path, module: str, version: str | None
) -> None:
    write(tmp_path, "go.mod", module)

    assert go_version(folder_reader(tmp_path)) == version


def test_go_runs_the_version_go_mod_names_else_its_default(tmp_path: Path) -> None:
    write(tmp_path, "go.mod", "module x\n\ngo 1.25.0\n")
    assert image(tmp_path) == "docker.io/library/golang:1.25"

    write(tmp_path, "go.mod", "module x\n")
    assert image(tmp_path) == "docker.io/library/golang:1"


@pytest.mark.parametrize(
    ("value", "major"),
    [
        ("22\n", "22"),
        ("v22.3.0\n", "22"),
        ("22.x", "22"),
        ("^22", "22"),
        ("lts/*\n", None),
        (">=18", None),
        ("", None),
    ],
)
@pytest.mark.parametrize("name", [".nvmrc", ".node-version"])
def test_node_reads_one_major_version_from_its_version_files(
    tmp_path: Path, name: str, value: str, major: str | None
) -> None:
    write(tmp_path, name, value)

    assert node_version(folder_reader(tmp_path)) == major


@pytest.mark.parametrize(
    ("engine", "major"), [("22.x", "22"), ("^20", "20"), (">=18", None)]
)
def test_node_reads_engines_node_from_package_json(
    tmp_path: Path, engine: str, major: str | None
) -> None:
    write(tmp_path, "package.json", json.dumps({"engines": {"node": engine}}))

    assert node_version(folder_reader(tmp_path)) == major


def test_node_reads_nvmrc_then_node_version_then_engines(tmp_path: Path) -> None:
    write(tmp_path, "package.json", json.dumps({"engines": {"node": "20"}}))
    read = folder_reader(tmp_path)
    assert node_version(read) == "20"

    write(tmp_path, ".node-version", "22\n")
    assert node_version(read) == "22"

    write(tmp_path, ".nvmrc", "24\n")
    assert node_version(read) == "24"


def test_node_runs_its_declared_major_else_lts(tmp_path: Path) -> None:
    write_node(tmp_path, {"engines": {"node": ">=18"}})
    assert image(tmp_path) == "docker.io/library/node:lts"

    write(tmp_path, ".nvmrc", "v22.3.0\n")
    assert image(tmp_path) == "docker.io/library/node:22"


def test_the_files_default_version_replaces_the_shipped_one(tmp_path: Path) -> None:
    write(tmp_path, "go.mod", "module x\n")
    configure('[toolchains.go]\ndefault_version = "1.25"\n')

    assert image(tmp_path) == "docker.io/library/golang:1.25"


def test_an_image_without_version_is_used_as_it_is(tmp_path: Path) -> None:
    write(tmp_path, "go.mod", "module x\n\ngo 1.25\n")
    configure('[toolchains.go]\nimage = "registry.example.com/golang:pinned"\n')

    assert image(tmp_path) == "registry.example.com/golang:pinned"


def test_an_image_with_version_but_none_to_put_there_names_the_table(
    tmp_path: Path,
) -> None:
    write(tmp_path, "uv.lock", "version = 1\n")
    configure('[toolchains.python]\nimage = "registry.example.com/uv:{version}"\n')

    with pytest.raises(ToolchainError, match=r"^\[toolchains\.python\] image"):
        resolve(tmp_path, SLUG)

    configure('default_version = "trixie"\n')
    assert image(tmp_path) == "registry.example.com/uv:trixie"


def test_a_repository_image_wins_over_the_files_which_wins_over_the_shipped(
    tmp_path: Path,
) -> None:
    write(tmp_path, "go.mod", "module x\n\ngo 1.24\n")
    assert image(tmp_path) == "docker.io/library/golang:1.24"

    configure('[toolchains.go]\nimage = "registry.example.com/golang:{version}"\n')
    assert image(tmp_path) == "registry.example.com/golang:1.24"

    configure(f'[repositories."{SLUG}"]\nimage = "localhost/go:{{version}}-tools"\n')
    assert image(tmp_path) == "localhost/go:1.24-tools"


def test_a_custom_root_cannot_fill_a_version(tmp_path: Path) -> None:
    configure(
        f'[repositories."{SLUG}"]\ninstall = "make"\ntest = "make test"\n'
        'image = "localhost/tools:{version}"\n'
    )

    with pytest.raises(ToolchainError, match=r'^\[repositories\."acme/widgets"\]'):
        resolve(tmp_path, SLUG)


def linked_folder(tmp_path: Path) -> Path:
    """Return a clone whose `web` folder links to a folder outside it."""
    outside = tmp_path / "host-only-fixture"
    outside.mkdir()
    write(outside, ".nvmrc", "18\n")
    write(outside, "package.json", json.dumps({"scripts": {"test": "jest"}}))
    clone = tmp_path / "repo"
    clone.mkdir()
    (clone / "web").symlink_to(outside)
    return clone


def test_a_version_file_through_a_linked_folder_is_not_read(tmp_path: Path) -> None:
    clone = linked_folder(tmp_path)

    assert node_version(folder_reader(clone, "web")) is None


def test_a_linked_version_file_is_not_read(tmp_path: Path) -> None:
    clone = linked_folder(tmp_path)
    (clone / ".nvmrc").symlink_to(clone / "web" / ".nvmrc")

    assert node_version(folder_reader(clone)) is None


def test_a_linked_package_json_stops_the_node_toolchain(tmp_path: Path) -> None:
    clone = linked_folder(tmp_path)
    (clone / "package.json").symlink_to(clone / "web" / "package.json")
    write(clone, "package-lock.json", "{}")

    with pytest.raises(ToolchainError, match=r"package\.json"):
        resolve(clone, SLUG)
