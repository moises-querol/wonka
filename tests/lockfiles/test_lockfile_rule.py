"""The rule every toolchain shares: an install fetches only approved packages."""

from __future__ import annotations

import json
import re
import subprocess
from collections.abc import Callable
from dataclasses import dataclass, replace
from pathlib import Path

import pytest
from helpers import (
    GO_DEFAULTS,
    NODE_DEFAULTS,
    PYTHON_DEFAULTS,
    commit_file,
    git,
    own_files,
)

from wonka import environment
from wonka.environment import install_dependencies
from wonka.git.repository import Repository
from wonka.lockfiles.model import LockFileError
from wonka.lockfiles.rule import additions
from wonka.toolchain import CUSTOM, RUST_DEFAULTS, Toolchain


@dataclass(frozen=True)
class Pin:
    """One package of a lock file."""

    name: str = "good"
    version: str = "1.0.0"
    source: str = "https://registry.example"
    hash: str = "aaaa"


GOOD, OTHER = Pin(), Pin("other")


def python_files(*pins: Pin) -> dict[str, str]:
    text = 'version = 1\n\n[[package]]\nname = "app"\nsource = { virtual = "." }\n'
    for pin in pins:
        text += (
            f'\n[[package]]\nname = "{pin.name}"\nversion = "{pin.version}"\n'
            f'source = {{ registry = "{pin.source}" }}\nwheels = [\n'
            f'    {{ url = "https://files.example/{pin.name}.whl", '
            f'hash = "sha256:{pin.hash}", size = 1 }},\n]\n'
        )
    return {"uv.lock": text}


def node_files(*pins: Pin) -> dict[str, str]:
    packages: dict[str, object] = {"": {"name": "app", "version": "0.1.0"}}
    for pin in pins:
        packages[f"node_modules/{pin.name}"] = {
            "version": pin.version,
            "resolved": f"{pin.source}/{pin.name}.tgz",
            "integrity": f"sha512-{pin.hash}",
        }
    return {
        "package-lock.json": json.dumps({"lockfileVersion": 3, "packages": packages})
    }


def go_files(*pins: Pin) -> dict[str, str]:
    mod, sums = "module example.com/app\n\ngo 1.24\n", ""
    for pin in pins:
        name = f"example.com/{pin.name}"
        mod += f"require {name} v{pin.version} // indirect\n"
        replaced = ""
        if pin.source != GOOD.source:
            replaced = "example.com/fork v1.0.0"
            mod += f"replace {name} => {replaced}\n"
        sums += f"{replaced or f'{name} v{pin.version}'} h1:{pin.hash}=\n"
    return {"go.mod": mod, "go.sum": sums}


def rust_files(*pins: Pin) -> dict[str, str]:
    text = 'version = 4\n\n[[package]]\nname = "app"\nversion = "0.1.0"\n'
    for pin in pins:
        text += (
            f'\n[[package]]\nname = "{pin.name}"\nversion = "{pin.version}"\n'
            f'source = "registry+{pin.source}"\nchecksum = "{pin.hash}"\n'
        )
    return {"Cargo.lock": text}


@dataclass(frozen=True)
class Kind:
    """A toolchain, the files that pin its packages, and changes to their form."""

    toolchain: Toolchain
    files: Callable[..., dict[str, str]]
    lock: str
    reformat: Callable[[str], str]


KINDS = [
    Kind(
        PYTHON_DEFAULTS,
        python_files,
        "uv.lock",
        lambda text: (
            text.replace(", size = 1", "").replace("version = 1\n", "version=1\n#\n")
            + '[options]\nexclude-newer = "2030-01-01"\n'
        ),
    ),
    Kind(
        NODE_DEFAULTS,
        node_files,
        "package-lock.json",
        lambda text: json.dumps(
            json.loads(text.replace('"0.1.0"', '"0.2.0"')), indent=4, sort_keys=True
        ),
    ),
    Kind(
        GO_DEFAULTS,
        go_files,
        "go.mod",
        lambda text: (
            text.replace("require ", "require (\n\t")
            .replace(" // indirect", "\n)")
            .replace("example.com/app", '"example.com/app"')
        ),
    ),
    Kind(
        RUST_DEFAULTS,
        rust_files,
        "Cargo.lock",
        lambda text: "# Generated\n" + text.replace('"0.1.0"', '"0.2.0"'),
    ),
]


@pytest.fixture(params=KINDS, ids=lambda kind: kind.toolchain.name)
def kind(request: pytest.FixtureRequest) -> Kind:
    return request.param


@pytest.fixture
def started(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """The folders whose install container started."""
    folders: list[str] = []

    def install(
        repository: Path,
        image: str,
        command: list[str],
        toolchain: Toolchain,
        timeout: int,
    ) -> subprocess.CompletedProcess[str]:
        folders.append(toolchain.folder)
        return subprocess.CompletedProcess(command, 0, "", "")

    monkeypatch.setattr(environment.sandbox, "install", install)
    return folders


def write(root: Path, files: dict[str, str]) -> None:
    for name, text in files.items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(text, encoding="utf-8")


def install(
    tmp_path: Path,
    toolchain: Toolchain,
    files: dict[str, str],
    *approved: dict[str, str],
) -> None:
    """Install a clone holding `files`, with each of `approved` a commit's files."""
    clone = tmp_path / "issues" / "1" / "repo"
    write(clone, files)
    install_dependencies(clone, (toolchain,), 60, [base.get for base in approved])


def refusal(
    tmp_path: Path,
    toolchain: Toolchain,
    files: dict[str, str],
    *approved: dict[str, str],
) -> str:
    with pytest.raises(LockFileError) as raised:
        install(tmp_path, toolchain, files, *approved)
    return str(raised.value)


@pytest.mark.parametrize(
    ("pin", "reason"),
    [
        (Pin("evil"), "new"),
        (replace(GOOD, version="1.0.1"), "another version"),
        (replace(GOOD, source="https://evil.example"), "another source"),
        (replace(GOOD, hash="bbbb"), "another hash"),
    ],
    ids=["added", "version", "source", "hash"],
)
def test_a_package_the_base_lacks_stops_before_the_install(
    tmp_path: Path, started: list[str], kind: Kind, pin: Pin, reason: str
) -> None:
    files = kind.files(OTHER, pin)

    message = refusal(tmp_path, kind.toolchain, files, kind.files(OTHER, GOOD))

    assert pin.name in message
    assert f"{pin.version} in {kind.lock} ({reason})" in message
    assert f"{OTHER.name} {OTHER.version}" not in message
    assert "add it to the base branch yourself" in message
    assert started == []


def test_an_allowed_package_installs_and_nothing_beyond_it(
    tmp_path: Path, started: list[str], kind: Kind
) -> None:
    base, files = kind.files(OTHER), kind.files(OTHER, GOOD)
    added = additions(kind.toolchain, base.get, files.get)
    assert [(a.file, a.earlier) for a in added] == [(kind.lock, ())]
    assert added[0].package.name.endswith(GOOD.name)
    allowed = {kind.lock: {added[0].package}}
    write(tmp_path, files)

    install_dependencies(tmp_path, (kind.toolchain,), 60, [base.get], allowed)

    assert started == ["."]
    for pins, reason in (
        ((GOOD, Pin("evil")), "new"),
        ((replace(GOOD, version="2.0.0"),), "another version"),
        ((replace(GOOD, hash="bbbb"),), "another hash"),
    ):
        write(tmp_path, kind.files(OTHER, *pins))
        with pytest.raises(LockFileError, match=rf"\({reason}\)"):
            install_dependencies(tmp_path, (kind.toolchain,), 60, [base.get], allowed)
    assert started == ["."]


def _without_hash(kind: Kind, files: dict[str, str]) -> dict[str, str]:
    """Return the files without the hash of the good package."""
    return {
        path: re.sub(
            r'(, |\n|, ?\n? *)?("integrity": |hash = |checksum = )"[^"]*aaaa"'
            r"|[^\n]* h1:aaaa=\n",
            "",
            text,
        )
        for path, text in files.items()
    }


def test_a_package_allowed_without_a_hash_is_bound_to_its_entry(
    tmp_path: Path, started: list[str], kind: Kind
) -> None:
    base = kind.files(replace(OTHER, hash="cccc"))
    files = _without_hash(kind, kind.files(replace(OTHER, hash="cccc"), GOOD))
    assert "aaaa" not in "".join(files.values())
    (added,) = additions(kind.toolchain, base.get, files.get)
    allowed = {kind.lock: {added.package}}

    write(tmp_path, files)
    install_dependencies(tmp_path, (kind.toolchain,), 60, [base.get], allowed)

    assert started == ["."]
    for pin in (
        GOOD,
        replace(GOOD, version="2.0.0"),
        replace(GOOD, source="https://evil.example"),
    ):
        changed = kind.files(replace(OTHER, hash="cccc"), pin)
        write(tmp_path, changed if pin == GOOD else _without_hash(kind, changed))
        with pytest.raises(LockFileError, match=GOOD.name):
            install_dependencies(tmp_path, (kind.toolchain,), 60, [base.get], allowed)
    assert started == ["."]


def test_a_package_allowed_from_another_source_is_bound_to_it(
    tmp_path: Path, started: list[str], kind: Kind
) -> None:
    base = kind.files(OTHER)
    files = kind.files(OTHER, replace(GOOD, source="https://other.example"))
    added = additions(kind.toolchain, base.get, files.get)
    allowed = {kind.lock: {item.package for item in added}}

    write(tmp_path, files)
    install_dependencies(tmp_path, (kind.toolchain,), 60, [base.get], allowed)

    assert started == ["."]
    write(tmp_path, kind.files(OTHER, GOOD))
    with pytest.raises(LockFileError, match=GOOD.name):
        install_dependencies(tmp_path, (kind.toolchain,), 60, [base.get], allowed)


def test_an_allowed_build_requirement_is_bound_to_its_range(
    tmp_path: Path, started: list[str]
) -> None:
    def files(requires: str) -> dict[str, str]:
        return {
            "pyproject.toml": f"[build-system]\nrequires = [{requires}]\n",
            "uv.lock": 'version = 1\n[[package]]\nname = "app"\n'
            'source = { editable = "." }\n',
        }

    base, changed = files('"hatchling"'), files('"hatchling", "good>=1"')
    (added,) = additions(PYTHON_DEFAULTS, base.get, changed.get)
    assert added.package.is_build_requirement
    allowed = {added.file: {added.package}}

    write(tmp_path, changed)
    install_dependencies(tmp_path, (PYTHON_DEFAULTS,), 60, [base.get], allowed)

    assert started == ["."]
    for other in ("good>=2", "good", "good @ https://evil.example/good.whl"):
        write(tmp_path, files(f'"hatchling", "{other}"'))
        with pytest.raises(LockFileError, match="good"):
            install_dependencies(tmp_path, (PYTHON_DEFAULTS,), 60, [base.get], allowed)


def test_a_package_is_allowed_in_its_own_lock_file_only(
    tmp_path: Path, started: list[str], kind: Kind
) -> None:
    base, files = kind.files(OTHER), kind.files(OTHER, GOOD)
    added = additions(kind.toolchain, base.get, files.get)
    allowed = {f"web/{kind.lock}": {added[0].package}}
    write(tmp_path, files)

    with pytest.raises(LockFileError, match=GOOD.name):
        install_dependencies(tmp_path, (kind.toolchain,), 60, [base.get], allowed)

    assert started == []


def test_the_same_packages_install(
    tmp_path: Path, started: list[str], kind: Kind
) -> None:
    files = kind.files(OTHER, GOOD)

    install(tmp_path, kind.toolchain, files, files)

    assert started == ["."]


def test_a_removed_package_is_allowed(
    tmp_path: Path, started: list[str], kind: Kind
) -> None:
    install(tmp_path, kind.toolchain, kind.files(GOOD), kind.files(OTHER, GOOD))

    assert started == ["."]


def test_another_form_or_version_of_the_project_is_allowed(
    tmp_path: Path, started: list[str], kind: Kind
) -> None:
    base = kind.files(GOOD)
    files = base | {kind.lock: kind.reformat(base[kind.lock])}
    assert files != base

    install(tmp_path, kind.toolchain, files, base)

    assert started == ["."]


def test_every_package_of_a_lock_file_the_base_lacks_is_new(
    tmp_path: Path, started: list[str], kind: Kind
) -> None:
    files = {
        path: text
        for name, text in kind.files(GOOD).items()
        for path, text in ((name, text), (f"new/{name}", text))
    }
    base = kind.files(GOOD)

    message = refusal(tmp_path, replace(kind.toolchain, folder="new"), files, base)

    assert f"1.0.0 in new/{kind.lock} (new)" in message
    assert started == []


@pytest.mark.parametrize("text", ["{{{", "[[package]]\nname = 1\n", '{"packages": 1}'])
def test_a_lock_file_that_cannot_be_read_stops_the_install(
    tmp_path: Path, started: list[str], kind: Kind, text: str
) -> None:
    if kind.lock == "go.mod":
        text = "require (\n"

    message = refusal(tmp_path, kind.toolchain, {kind.lock: text}, kind.files(GOOD))

    assert message.startswith(f"{kind.lock} cannot be read")
    assert started == []


def test_a_lock_file_that_is_not_text_stops_the_install(
    tmp_path: Path, started: list[str], kind: Kind
) -> None:
    (tmp_path / kind.lock).write_bytes(b"\xff\xfe")

    with pytest.raises(LockFileError, match=f"^{kind.lock} cannot be read"):
        install_dependencies(tmp_path, (kind.toolchain,), 60, ())

    assert started == []


def test_a_linked_lock_file_stops_the_install(
    tmp_path: Path, started: list[str], kind: Kind
) -> None:
    write(tmp_path, {f"elsewhere/{kind.lock}": kind.files(GOOD)[kind.lock]})
    (tmp_path / kind.lock).symlink_to(f"elsewhere/{kind.lock}")

    with pytest.raises(LockFileError, match=f"^{kind.lock} is a link"):
        install_dependencies(tmp_path, (kind.toolchain,), 60, (own_files(tmp_path),))

    assert started == []


def test_a_package_either_approved_commit_has_is_allowed(
    tmp_path: Path, started: list[str], kind: Kind
) -> None:
    old, new = replace(OTHER, version="0.9.0"), OTHER

    install(
        tmp_path,
        kind.toolchain,
        kind.files(GOOD, old),
        kind.files(GOOD, new),
        kind.files(GOOD, old),
    )

    assert started == ["."]


def test_a_custom_command_is_checked_against_every_lock_file_it_could_read(
    tmp_path: Path, started: list[str]
) -> None:
    base = python_files(GOOD) | node_files(GOOD)
    toolchain = replace(PYTHON_DEFAULTS, install="make install")
    install(tmp_path, toolchain, base, base)

    message = refusal(tmp_path, toolchain, base | node_files(Pin("evil")), base)

    assert "evil 1.0.0 in package-lock.json (new)" in message
    assert started == ["."]


def test_a_toolchain_without_a_lock_file_installs_unchecked(
    tmp_path: Path, started: list[str]
) -> None:
    toolchain = Toolchain(CUSTOM, "image", "pnpm install", "pnpm test")

    install(tmp_path, toolchain, {"pnpm-lock.yaml": "anything"})

    assert started == ["."]


def test_an_install_that_would_be_skipped_is_still_checked(
    tmp_path: Path, started: list[str]
) -> None:
    (tmp_path / ".git").mkdir()
    write(tmp_path, {**python_files(GOOD), ".venv/bin/python": ""})
    install_dependencies(tmp_path, (PYTHON_DEFAULTS,), 60, [own_files(tmp_path)])
    install_dependencies(tmp_path, (PYTHON_DEFAULTS,), 60, [own_files(tmp_path)])
    assert started == ["."]

    with pytest.raises(LockFileError, match=r"good 1\.0\.0 in uv\.lock"):
        install_dependencies(tmp_path, (PYTHON_DEFAULTS,), 60, [python_files().get])


def test_no_folder_is_installed_when_the_last_one_is_refused(
    tmp_path: Path, started: list[str]
) -> None:
    web = replace(NODE_DEFAULTS, folder="web")
    files = node_files(Pin("evil"))
    write(
        tmp_path,
        {**python_files(GOOD), "web/package-lock.json": files["package-lock.json"]},
    )

    with pytest.raises(LockFileError, match=r"evil 1\.0\.0 in web/package-lock\.json"):
        install_dependencies(
            tmp_path, (PYTHON_DEFAULTS, web), 60, [python_files(GOOD).get]
        )

    assert started == []


def test_a_lock_file_an_earlier_install_rewrites_is_not_installed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    base = {f"{name}/uv.lock": python_files(GOOD)["uv.lock"] for name in ("a", "b")}
    write(tmp_path, base)
    installed: list[str] = []

    def rewrites(
        repository: Path, image: str, command: list[str], toolchain: Toolchain, _: int
    ) -> subprocess.CompletedProcess[str]:
        installed.append(toolchain.folder)
        write(repository / "b", python_files(Pin("evil")))
        return subprocess.CompletedProcess(command, 0, "", "")

    monkeypatch.setattr(environment.sandbox, "install", rewrites)
    toolchains = [replace(PYTHON_DEFAULTS, folder=name) for name in ("a", "b")]

    with pytest.raises(LockFileError, match=r"evil 1\.0\.0 in b/uv\.lock"):
        install_dependencies(tmp_path, toolchains, 60, [base.get])

    assert installed == ["a"]


def test_the_message_is_bounded_and_holds_no_markup(
    tmp_path: Path, started: list[str]
) -> None:
    names = [f"<img>`\x1b {index:02}" + "x" * 300 for index in range(12)]

    files = node_files(*(Pin(name) for name in names))
    message = refusal(tmp_path, NODE_DEFAULTS, files, node_files())

    assert not set("`\x1b\n") & set(message)
    assert "and 2 more" in message
    assert len(message) < 10 * 150 + 500


def test_the_base_and_the_commit_the_branch_left_are_approved(tmp_path: Path) -> None:
    origin, clone = tmp_path / "origin", tmp_path / "clone"
    origin.mkdir()
    git(origin, "init", "--initial-branch", "main")
    commit_file(origin, "uv.lock", "old\n")
    git(tmp_path, "clone", str(origin), str(clone))
    repository = Repository(clone)
    repository.create_branch("work")
    commit_file(clone, "uv.lock", "changed on the branch\n")
    commit_file(origin, "uv.lock", "new\n")
    commit_file(origin, "crates/one/Cargo.toml", "")
    commit_file(origin, "crates/a b/Cargo.toml", "")
    commit_file(origin, "crates/README.md", "")
    (origin / "link").symlink_to("uv.lock")
    git(origin, "add", "link")
    git(origin, "commit", "--message", "Link")
    # Neither a tag nor a local branch can stand in for the remote branch.
    git(clone, "tag", "origin/main", "work")
    git(clone, "branch", "origin/main", "work")
    repository.fetch()

    base, fork = repository.approved_files()

    assert (base("uv.lock"), fork("uv.lock")) == ("new\n", "old\n")
    assert (base("link"), base("missing"), base("a/b")) == (None, None, None)
    # A path with a final slash gives the folders in it, and no file or link.
    assert (base("/"), fork("/")) == ("crates", None)
    assert base("crates/") == "a b\none"
    assert (base("crates/one/"), base("uv.lock/"), base("none/")) == (None, None, None)
    git(clone, "merge", "-X", "ours", "refs/remotes/origin/main")
    (only,) = repository.approved_files()
    assert only("uv.lock") == "new\n"
