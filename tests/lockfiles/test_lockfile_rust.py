"""What `cargo fetch --locked` fetches besides the crates of the registry."""

from __future__ import annotations

import pytest

from wonka.lockfiles import rust
from wonka.lockfiles.model import LockFileError, Package

REGISTRY = "registry+https://github.com/rust-lang/crates.io-index"


def packages(files: dict[str, str], folder: str = ".") -> set[Package]:
    return set().union(*rust.read(files.get, folder).packages.values())


def crate(name: str = "a", source: str = REGISTRY, key: str = "package") -> str:
    return f'[[{key}]]\nname = "{name}"\nversion = "1.0.0"\nsource = "{source}"\n'


def test_a_git_commit_is_the_source_of_its_crate() -> None:
    one, two = (
        packages({"Cargo.lock": crate(source=f"git+https://example.com/a#{commit}")})
        for commit in ("abc", "def")
    )

    assert one != two


def test_a_patch_nothing_uses_counts_since_cargo_fetches_it() -> None:
    assert packages({"Cargo.lock": crate("evil", key="patch.unused")})


def test_the_checksums_of_the_first_lock_files_are_found() -> None:
    text = crate() + f'[metadata]\n"checksum a 1.0.0 ({REGISTRY})" = "aaaa"\n'

    (package,) = packages({"Cargo.lock": text})

    assert package.hashes == {"aaaa"}


@pytest.mark.parametrize(
    "text",
    [
        '[source.crates-io]\nreplace-with = "evil"\n',
        '[registries.x]\nindex = "https://evil.example"\n',
        'paths = ["vendor"]\n',
        '[build]\nrustc-wrapper = "./fetch.sh"\n',
    ],
)
@pytest.mark.parametrize("file", [".cargo/config.toml", ".cargo/config"])
def test_settings_that_redirect_a_fetch_are_noted(file: str, text: str) -> None:
    assert list(rust.read({file: text}.get, "crate").settings) == [file]


def test_settings_that_do_not_are_left_out() -> None:
    text = '[alias]\nb = "build"\n[build]\njobs = 2\n[term]\ncolor = "never"\n'

    assert rust.read({".cargo/config.toml": text}.get, ".").settings == {}


def test_the_lock_file_of_the_workspace_a_crate_names_counts() -> None:
    files = {
        "crate/Cargo.toml": '[package]\nname = "c"\nworkspace = "../other"\n',
        "other/Cargo.lock": crate("evil"),
    }

    assert {package.name for package in packages(files, "crate")} == {"evil"}


def test_a_workspace_outside_the_repository_cannot_be_read() -> None:
    files = {"Cargo.toml": '[package]\nname = "c"\nworkspace = "../other"\n'}

    with pytest.raises(LockFileError, match=r"Cargo\.toml cannot be read"):
        packages(files)


def test_a_checksum_without_a_source_cannot_be_read() -> None:
    text = '[[package]]\nname = "a"\nversion = "1"\nchecksum = "aaaa"\n'

    with pytest.raises(LockFileError, match=r"Cargo\.lock cannot be read"):
        packages({"Cargo.lock": text})
