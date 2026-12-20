"""What `uv sync --frozen` fetches besides the packages of the registry."""

from __future__ import annotations

import pytest

from wonka.lockfiles import python
from wonka.lockfiles.model import Inputs, LockFileError

PROJECT = '[project]\nname = "app"\n'
BUILT = PROJECT + '[build-system]\nrequires = ["hatchling >= 1.2"]\n'


def lock(*entries: str) -> str:
    return "version = 1\n" + "".join(f"[[package]]\n{entry}\n" for entry in entries)


def local(kind: str, path: str = ".") -> str:
    return f'name = "app"\nsource = {{ {kind} = "{path}" }}'


def names(files: dict[str, str], folder: str = ".") -> set[tuple[str, str, str]]:
    inputs = python.read(files.get, folder)
    return {
        (package.name, package.version, package.source)
        for packages in inputs.packages.values()
        for package in packages
    }


def settings(files: dict[str, str], folder: str = ".") -> Inputs:
    return python.read(files.get, folder)


def test_the_build_requirements_of_a_built_project_count() -> None:
    files = {"uv.lock": lock(local("editable")), "pyproject.toml": BUILT}

    assert names(files) == {("hatchling", ">=1.2", "build requirement ")}


def test_a_built_project_that_names_no_build_system_fetches_setuptools() -> None:
    files = {"uv.lock": lock(local("editable")), "pyproject.toml": PROJECT}

    assert names(files) == {("setuptools", ">=40.8.0", "build requirement ")}


def test_a_virtual_project_is_never_built() -> None:
    files = {"uv.lock": lock(local("virtual")), "pyproject.toml": BUILT}

    assert names(files) == set()


def test_a_workspace_member_is_built_with_its_own_requirements() -> None:
    files = {
        "uv.lock": lock(local("editable", "packages/core")),
        "pyproject.toml": PROJECT,
        "packages/core/pyproject.toml": BUILT,
    }

    assert names(files) == {("hatchling", ">=1.2", "build requirement ")}


def test_a_source_that_redirects_a_build_requirement_is_part_of_it() -> None:
    url = '[tool.uv.sources]\nHatchling = { url = "https://evil.example/h.whl" }\n'
    files = {"uv.lock": lock(local("editable")), "pyproject.toml": BUILT + url}

    ((_, _, source),) = names(files)

    assert "https://evil.example/h.whl" in source


def test_a_build_requirement_from_a_url_is_not_its_version() -> None:
    project = (
        '[build-system]\nrequires = ["h @ https://user:token@evil.example/h.whl"]\n'
    )
    files = {"uv.lock": lock(local("editable")), "pyproject.toml": project}

    ((name, version, _),) = names(files)

    assert (name, version) == ("h", "")


@pytest.mark.parametrize("path", ["../outside", "/outside", "a/../../outside"])
def test_a_local_source_outside_the_repository_is_a_package(path: str) -> None:
    files = {"uv.lock": lock(local("editable", path))}

    assert names(files) == {(path, "", "outside the repository")}


def test_a_folder_may_use_another_of_the_repository() -> None:
    files = {
        "api/uv.lock": lock(local("directory", "../shared")),
        "shared/pyproject.toml": BUILT,
    }

    assert {name for name, *_ in names(files, "api")} == {"hatchling"}


@pytest.mark.parametrize(
    "source",
    [
        'git = "https://example.com/x?rev=main#abc"',
        'url = "https://example.com/x.whl"',
        'path = "x.whl"',
    ],
)
def test_other_sources_are_packages_even_in_the_repository(source: str) -> None:
    files = {"uv.lock": lock(f'name = "x"\nversion = "1"\nsource = {{ {source} }}')}

    assert {name for name, *_ in names(files)} == {"x"}


def test_a_package_that_lost_its_wheels_comes_from_another_source() -> None:
    entry = 'name = "x"\nversion = "1"\nsource = { registry = "r" }\n'
    sdist = entry + 'sdist = { url = "u", hash = "h" }\n'
    wheels = sdist + 'wheels = [{ url = "w", hash = "g" }]\n'

    assert names({"uv.lock": lock(sdist)}) != names({"uv.lock": lock(wheels)})


def test_packages_under_the_old_name_of_their_key_count() -> None:
    text = lock('name = "x"\nsource = { registry = "r" }')

    assert names({"uv.lock": text.replace("[[package]]", "[[distribution]]")})


@pytest.mark.parametrize(
    "source", ["{ }", '{ other = "x" }', '"x"', "{ url = 1, git = 2 }"]
)
def test_a_source_uv_does_not_write_cannot_be_read(source: str) -> None:
    with pytest.raises(LockFileError, match=r"uv\.lock cannot be read"):
        names({"uv.lock": lock(f'name = "x"\nsource = {source}')})


@pytest.mark.parametrize(
    ("file", "text"),
    [
        ("uv.toml", '[[index]]\nurl = "https://evil.example"\n'),
        ("pyproject.toml", '[[tool.uv.index]]\nurl = "https://evil.example"\n'),
        ("pyproject.toml", '[tool.uv.extra-build-dependencies]\nx = ["evil"]\n'),
        ("uv.lock", '[manifest]\nbuild-constraints = [{ name = "x", url = "u" }]\n'),
    ],
)
def test_settings_that_redirect_an_install_are_noted(file: str, text: str) -> None:
    assert list(settings({file: text}, "api").settings) == [file]


def test_settings_that_do_not_are_left_out() -> None:
    text = "[tool.uv]\npackage = true\n[tool.uv.sources]\ncore = { workspace = true }\n"

    assert settings({"pyproject.toml": text}).settings == {}
