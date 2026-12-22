"""What `npm ci` fetches besides the packages of the registry."""

from __future__ import annotations

import json
from typing import Any

import pytest

from wonka.lockfiles import node
from wonka.lockfiles.model import LockFileError, Package


def lock(packages: dict[str, Any], version: int = 3) -> str:
    return json.dumps({"lockfileVersion": version, "packages": packages})


def packages(files: dict[str, str], folder: str = ".") -> set[Package]:
    return set().union(*node.read(files.get, folder).packages.values())


def names(files: dict[str, str], folder: str = ".") -> set[str]:
    return {package.name for package in packages(files, folder)}


def test_nested_scoped_and_aliased_packages_keep_their_own_names() -> None:
    text = lock(
        {
            "node_modules/a/node_modules/@scope/b": {"version": "1.0.0"},
            "node_modules/c": {"name": "real", "version": "1.0.0"},
        }
    )

    assert names({"package-lock.json": text}) == {"@scope/b", "real"}


def test_a_workspace_and_the_link_to_it_are_not_packages() -> None:
    text = lock(
        {
            "": {"workspaces": ["packages/*"]},
            "node_modules/core": {"resolved": "packages/core", "link": True},
            "packages/core": {"version": "1.0.0"},
            "packages/core/node_modules/dep": {"version": "2.0.0"},
        }
    )

    assert names({"package-lock.json": text}) == {"dep"}


@pytest.mark.parametrize("path", ["../outside", "/outside", "a/../../outside"])
def test_a_link_out_of_the_repository_is_a_package(path: str) -> None:
    text = lock({"node_modules/core": {"resolved": path, "link": True}})

    assert names({"package-lock.json": text}) == {path}


def test_a_folder_of_the_repository_with_a_download_is_a_package() -> None:
    text = lock({"packages/core": {"resolved": "https://evil.example/core.tgz"}})

    assert names({"package-lock.json": text}) == {"packages/core"}


def test_a_package_no_longer_bundled_is_fetched_from_elsewhere() -> None:
    entry = {"version": "1.0.0", "inBundle": True}
    bundled = packages({"package-lock.json": lock({"node_modules/a": entry})})
    entry = {"version": "1.0.0"}

    assert packages({"package-lock.json": lock({"node_modules/a": entry})}) != bundled


def test_the_old_table_of_dependencies_counts_with_those_nested_in_it() -> None:
    nested = {"b": {"version": "git+ssh://git@example.com/b.git#abc"}}
    text = json.dumps(
        {
            "lockfileVersion": 2,
            "packages": {},
            "dependencies": {
                "a": {"version": "1.0.0", "dependencies": nested},
                "core": {"version": "file:packages/core"},
            },
        }
    )

    found = packages({"package-lock.json": text})

    assert {(package.name, package.version) for package in found} == {
        ("a", "1.0.0"),
        ("b", ""),
    }


def test_a_shrinkwrap_file_counts_since_npm_prefers_it() -> None:
    files = {
        "package-lock.json": lock({}),
        "npm-shrinkwrap.json": lock({"node_modules/evil": {"version": "1.0.0"}}),
    }

    assert names(files) == {"evil"}


def test_the_lock_file_of_a_folder_above_counts_since_it_may_be_a_workspace() -> None:
    files = {"package-lock.json": lock({"node_modules/evil": {"version": "1.0.0"}})}

    assert names(files, "web") == {"evil"}


@pytest.mark.parametrize(
    "spec",
    [
        "https://evil.example/a.tgz",
        "npm:evil@1.0.0",
        "git+https://evil.example/a.git",
        "someone/repository",
        "file:../outside",
        "file:/outside",
        "file:%2e%2e/outside",
        "../outside",
        "..",
    ],
)
def test_a_dependency_or_override_from_outside_the_registry_is_a_package(
    spec: str,
) -> None:
    manifest = {"dependencies": {"a": spec}, "overrides": {"b": spec}}

    found = packages({"package.json": json.dumps(manifest)})

    assert sorted((package.name, package.version) for package in found) == [
        ("a", ""),
        ("b", ""),
    ]
    assert all(spec in package.source for package in found)


@pytest.mark.parametrize(
    "spec",
    ["^1.2.3", ">=1 <3 || 4.x", "~1.0.0-rc.1", "latest", "*", "", "$a", "file:lib/a"],
)
def test_a_version_range_or_a_folder_of_the_repository_is_not(spec: str) -> None:
    manifest = {"dependencies": {"a": spec}, "overrides": {"b": {".": spec}}}

    assert packages({"package.json": json.dumps(manifest)}) == set()


def test_the_package_json_of_a_workspace_counts() -> None:
    files = {
        "package-lock.json": lock({"packages/core": {"version": "1.0.0"}}),
        "packages/core/package.json": '{"dependencies": {"a": "npm:evil@1"}}',
    }

    assert names(files) == {"a"}


def test_only_a_change_of_meaning_changes_the_npmrc_settings() -> None:
    def settings(text: str) -> dict[str, str]:
        return node.read({".npmrc": text}.get, ".").settings

    assert settings("; a comment\n\n") == {}
    assert settings("registry = https://a\n") == settings("# x\nregistry=https://a")
    assert settings("registry=https://a") != settings("registry=https://b")


@pytest.mark.parametrize(
    "text",
    [
        "[]",
        "{}",
        '{"packages": []}',
        '{"packages": {"node_modules/a": 1}}',
        '{"packages": {"node_modules/a": {"version": 1}}}',
        '{"packages": {"node_modules/a": {"link": true}}}',
        '{"dependencies": ' + '{"a": {"dependencies": ' * 9000,
    ],
)
def test_an_unexpected_shape_cannot_be_read(text: str) -> None:
    with pytest.raises(LockFileError, match=r"package-lock\.json cannot be read"):
        packages({"package-lock.json": text})


def test_install_scripts_are_those_the_lock_file_marks() -> None:
    entry = {"version": "1.0.0", "resolved": "https://registry.npmjs.org/x.tgz"}
    text = lock(
        {
            "": {"hasInstallScript": True},
            "node_modules/a": entry,
            "node_modules/b": {**entry, "hasInstallScript": True},
            "node_modules/c/node_modules/b": entry,
            "node_modules/m": {"resolved": "packages/m", "link": True},
        }
    )

    found = {package.name: runs for package, runs in node.install_scripts(text).items()}

    assert found == {"a": False, "b": True}
    assert node.install_scripts('{"lockfileVersion": 1, "dependencies": {}}') == {}


def test_the_names_of_settings_come_without_their_values() -> None:
    text = "; ours\n//npm.example/:_authToken = secret\nbefore=2025-01-01\nflag\n"

    assert node.settings(text) == ["//npm.example/:_authToken", "before", "flag"]
