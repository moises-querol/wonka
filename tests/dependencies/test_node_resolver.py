"""npm chooses the Node packages, running nothing, and the registry vouches for them."""

from __future__ import annotations

import json
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from fake_npm import SHA1, FakeNpm, FakeNpmRegistry, Release, sha512, text
from helpers import configure

from wonka import environment
from wonka.dependencies import npm
from wonka.dependencies.checks import Resolved
from wonka.dependencies.node import specifier
from wonka.dependencies.resolution import Request
from wonka.dependencies.resolver import Outcome, resolve
from wonka.toolchain import NODE_DEFAULTS

MS = Release("ms", "2.1.2")
ODD = Release("is-odd", "3.0.1")
MANIFEST = {"name": "app", "dependencies": {"ms": "2.1.2"}}
LOCK = {"lockfileVersion": 3, "packages": {"": MANIFEST, MS.location: MS.entry()}}
BASE = {"package.json": text(MANIFEST), "package-lock.json": text(LOCK)}
INSTALL = ["npm", "install", "--package-lock-only", "--ignore-scripts", "--logs-max=0"]
KEEPS_VERSION = "--lockfile-version=3"
SECRET = "hunter2"


@pytest.fixture
def npm_runs(monkeypatch: pytest.MonkeyPatch) -> FakeNpm:
    fake = FakeNpm([ODD])
    monkeypatch.setattr(environment.sandbox, "install", fake)
    return fake


@pytest.fixture
def registry(monkeypatch: pytest.MonkeyPatch) -> FakeNpmRegistry:
    fake = FakeNpmRegistry()
    fake.publish(ODD)
    monkeypatch.setattr(npm, "releases", fake.releases)
    return fake


def add(
    tmp_path: Path,
    *requests: Request,
    base: dict[str, str] = BASE,
    folder: str = ".",
) -> Outcome:
    wanted = requests or (Request("is-odd", "^3", folder, development=False),)
    toolchain = replace(NODE_DEFAULTS, folder=folder)
    return resolve(base.get, (toolchain,), wanted, tmp_path)


def only(outcome: Outcome) -> Resolved:
    (facts,) = outcome.facts.values()
    return facts


def without_limit(command: list[str]) -> list[str]:
    """Return a command without the option on age, which holds the time."""
    if "--before" not in command:
        return command
    place = command.index("--before")
    return command[:place] + command[place + 2 :]


@pytest.mark.usefixtures("registry")
def test_npm_adds_the_requests_to_the_base_files_and_runs_no_script(
    tmp_path: Path, npm_runs: FakeNpm
) -> None:
    outcome = add(
        tmp_path,
        Request("@types/node", "", ".", development=True),
        Request("is-odd", "^3 || >=4 <5", ".", development=False),
        Request("left-pad", "=1.3.0", ".", development=False),
        Request("ms", "~2.1", ".", development=True),
    )

    shared = [*INSTALL, "--save", KEEPS_VERSION]
    assert [without_limit(command) for command in npm_runs.commands] == [
        # `ms` runs already, so it does not become a development package.
        [*shared, "--save-prod", "--", "is-odd@^3 || >=4 <5", "ms@~2.1"],
        [*shared, "--save-prod", "--save-exact", "--", "left-pad@1.3.0"],
        [*shared, "--save-dev", "--", "@types/node"],
    ]
    assert set(outcome.files) == {"package.json", "package-lock.json"}
    locked = json.loads(outcome.files["package-lock.json"])["packages"]
    assert locked[MS.location] == MS.entry()
    assert not (tmp_path / "resolving").exists()


@pytest.mark.usefixtures("registry")
def test_npm_prefers_versions_that_are_old_enough(
    tmp_path: Path, npm_runs: FakeNpm
) -> None:
    add(tmp_path)

    (command,) = npm_runs.commands
    limit = datetime.fromisoformat(command[command.index("--before") + 1])
    assert abs(datetime.now(UTC) - limit - timedelta(days=7)) < timedelta(minutes=1)
    assert command.index("--") > command.index("--before")


@pytest.mark.usefixtures("registry")
@pytest.mark.parametrize(
    "own", ["before=2025-01-01\n", "; ours\n min-release-age = 3\n", None]
)
def test_a_project_or_operator_that_decides_the_age_gets_no_limit(
    tmp_path: Path, npm_runs: FakeNpm, own: str | None
) -> None:
    if own is None:
        configure("[dependencies]\nmin_age_days = 0\n")

    add(tmp_path, base=BASE | ({".npmrc": own} if own else {}))

    assert "--before" not in npm_runs.commands[0]


@pytest.mark.usefixtures("registry")
def test_a_request_only_a_new_release_meets_is_tried_without_the_limit(
    tmp_path: Path, npm_runs: FakeNpm
) -> None:
    npm_runs.failures = [("--before", "npm error code ETARGET\n")]

    outcome = add(tmp_path)

    assert ["--before" in command for command in npm_runs.commands] == [True, False]
    assert len(outcome.additions) == 1


@pytest.mark.parametrize(
    ("output", "reason"),
    [
        ("npm ERR! code E404\n", "E404: the registry has no such package or version"),
        ("npm error code ETARGET\n", "ETARGET: no release fits the range"),
        (
            "npm error code ERESOLVE\n"
            'npm error peer react@"^18.3.1" from react-dom@18.3.1\n'
            f'npm error peer react@"{SECRET}`" from x@1\n',
            r'`peer react@"\^18\.3\.1" from react-dom@18\.3\.1`\)',
        ),
        ("npm error code EWHATEVER\n", "stopped with EWHATEVER. Comment"),
        ("", "stopped with an error without a code"),
    ],
)
def test_a_request_npm_cannot_answer_says_why_but_quotes_no_setting(
    tmp_path: Path, npm_runs: FakeNpm, output: str, reason: str
) -> None:
    said = f"{output}npm error https://user:{SECRET}@npm.example/ did not answer\n"
    npm_runs.failures = [("install", said), ("install", said)]
    logged: list[Any] = []

    @contextmanager
    def record(entry: Any) -> Iterator[None]:
        yield
        logged.append(entry)

    with (
        environment.recording(record),
        pytest.raises(ValueError, match=reason) as raised,
    ):
        add(tmp_path, base=BASE | {".npmrc": f"_authToken={SECRET}\n"})

    assert "`is-odd@^3`" in str(raised.value)
    assert SECRET not in str(raised.value)
    assert [entry["exit_code"] for entry in logged] == [1, 1]
    assert SECRET not in str(logged)
    assert not (tmp_path / "resolving").exists()


def test_the_facts_of_a_package_that_passes(
    tmp_path: Path, npm_runs: FakeNpm, registry: FakeNpmRegistry
) -> None:
    facts = only(add(tmp_path))

    assert facts.released == datetime(2020, 1, 1, 10, tzinfo=UTC)
    assert facts.from_public_registry is True
    assert facts.hash_verified is True
    assert facts.runs_code is False
    assert facts.withdrawn is False
    assert registry.paths == ["is-odd", "is-odd/3.0.1"]


@pytest.mark.parametrize(
    ("locked", "expected"),
    [
        ({"integrity": sha512("other")}, {"hash_verified": False}),
        ({"integrity": None}, {"hash_verified": False}),
        # SHA-1 alone proves nothing, even when the registry lists it.
        ({"integrity": SHA1}, {"hash_verified": False}),
        ({"integrity": f"{SHA1} {sha512(ODD.url)}"}, {"hash_verified": True}),
        ({"resolved": None}, {"from_public_registry": False, "released": None}),
        (
            {"resolved": "https://registry.npmjs.org/evil/-/evil-1.0.0.tgz"},
            {"from_public_registry": False, "hash_verified": True},
        ),
        (
            {"resolved": None, "integrity": None, "inBundle": True},
            {"from_public_registry": False, "hash_verified": False, "runs_code": None},
        ),
    ],
)
def test_the_facts_follow_what_the_lock_file_pins(
    tmp_path: Path,
    npm_runs: FakeNpm,
    registry: FakeNpmRegistry,
    locked: dict[str, Any],
    expected: dict[str, object],
) -> None:
    npm_runs.gains = [replace(ODD, locked=locked)]

    facts = only(add(tmp_path))

    assert {name: getattr(facts, name) for name in expected} == expected


def test_a_private_package_is_not_named_to_the_public_registry(
    tmp_path: Path, npm_runs: FakeNpm, registry: FakeNpmRegistry
) -> None:
    npm_runs.gains = [replace(ODD, locked={"resolved": "https://npm.example/x.tgz"})]

    assert only(add(tmp_path)).from_public_registry is False
    assert registry.paths == []


@pytest.mark.parametrize(
    ("marked", "scripts", "runs_code"),
    [
        (None, {}, False),
        (True, {}, True),
        (None, {"postinstall": "x"}, True),
        (True, {"postinstall": "x"}, True),
        (None, "unclear", None),
    ],
)
def test_the_lock_file_alone_does_not_say_that_nothing_runs(
    tmp_path: Path,
    npm_runs: FakeNpm,
    registry: FakeNpmRegistry,
    marked: bool | None,
    scripts: object,
    runs_code: bool | None,
) -> None:
    npm_runs.gains = [replace(ODD, locked={"hasInstallScript": marked})]
    registry.publish(ODD, scripts=scripts)

    assert only(add(tmp_path)).runs_code is runs_code


@pytest.mark.parametrize("answer", [404, 503])
def test_a_registry_without_an_answer_leaves_the_facts_unknown(
    tmp_path: Path, npm_runs: FakeNpm, registry: FakeNpmRegistry, answer: int
) -> None:
    registry.answers["is-odd/3.0.1"] = answer

    facts = only(add(tmp_path))

    missing = answer == 404
    assert facts.hash_verified is (False if missing else None)
    assert facts.withdrawn is missing
    assert (facts.released, facts.runs_code) == (None, None)


def test_an_alias_is_the_package_it_stands_for(
    tmp_path: Path, npm_runs: FakeNpm, registry: FakeNpmRegistry
) -> None:
    alias = replace(ODD, locked={"name": "is-odd"}, place="node_modules/is-odd-cjs")
    npm_runs.gains = [alias]

    facts = only(add(tmp_path))

    assert facts.package.name == "is-odd"
    assert facts.hash_verified is True


@pytest.mark.usefixtures("registry")
def test_npm_sees_the_workspace_and_the_folders_above_but_nothing_else(
    tmp_path: Path, npm_runs: FakeNpm
) -> None:
    link = {"node_modules/m": {"resolved": "packages/m", "link": True}}
    lock = {"lockfileVersion": 3, "packages": {"": {}, "packages/m": {}, **link}}
    base = {
        "package.json": "{}",
        ".npmrc": "fund=false\n",
        "web/package.json": text(MANIFEST),
        "web/package-lock.json": text(lock),
        "web/packages/m/package.json": '{"name": "m"}',
        "web/.npmrc": "save-exact=true\n",
        "web/index.js": "run()\n",
        "uv.lock": "version = 1\n",
    }

    outcome = add(tmp_path, base=base, folder="web")

    assert set(npm_runs.seen) == set(base) - {"web/index.js", "uv.lock"}
    assert set(outcome.files) == {"web/package.json", "web/package-lock.json"}


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        ({"npm-shrinkwrap.json": text(LOCK)}, "does not change npm-shrinkwrap.json"),
        (
            {
                "package-lock.json": text(
                    {"packages": {"node_modules/x": {"resolved": "../x", "link": True}}}
                )
            },
            r"\.\./x is outside the repository",
        ),
        ({"package-lock.json": "{"}, r"package-lock\.json"),
        ({"package.json": "[]"}, r"package\.json"),
    ],
)
def test_a_project_wonka_cannot_change_is_an_error(
    tmp_path: Path, npm_runs: FakeNpm, change: dict[str, str], reason: str
) -> None:
    with pytest.raises(ValueError, match=reason):
        add(tmp_path, base=BASE | change)

    assert npm_runs.commands == []


@pytest.mark.usefixtures("registry")
def test_the_first_lock_file_version_stays_and_says_nothing_of_scripts(
    tmp_path: Path, npm_runs: FakeNpm, monkeypatch: pytest.MonkeyPatch
) -> None:
    old = {"lockfileVersion": 1, "dependencies": {"ms": MS.entry()}}

    def locks(folder: Path, image: str, command: list[str], *rest: object) -> Any:
        npm_runs.commands.append(command)
        new = old | {"dependencies": {"ms": MS.entry(), "is-odd": ODD.entry()}}
        (folder / "package-lock.json").write_text(text(new), encoding="utf-8")
        return environment.subprocess.CompletedProcess(command, 0, "", "")

    monkeypatch.setattr(environment.sandbox, "install", locks)

    facts = only(add(tmp_path, base=BASE | {"package-lock.json": text(old)}))

    assert "--lockfile-version=1" in npm_runs.commands[0]
    assert facts.hash_verified is True
    assert facts.runs_code is None


@pytest.mark.parametrize(
    ("version", "expected"),
    [
        ("", ""),
        ("1.2.3", "1.2.3"),
        ("=1.2.3", "1.2.3"),
        *[
            (same, same)
            for same in (
                *(
                    "^1.2",
                    "~1.2.3",
                    ">=1.2 <2",
                    ">= 1.2.0 < 2",
                    "1.x",
                    "1.2.*",
                    "1",
                    "*",
                ),
                *("^1 || ^2", "^2.0.0-rc.1", "1.0.0-beta.2+build.5"),
            )
        ],
    ],
)
def test_a_range_is_one_npm_knows(version: str, expected: str) -> None:
    assert specifier(version) == expected


@pytest.mark.parametrize(
    "version",
    [
        *("latest", "next", "npm:evil@1", "https://x", "git+ssh://x", "file:../x"),
        *(
            "--before=1",
            "1 --force",
            "^1.2-beta",
            ">=1,<2",
            "~=1.2",
            "||",
            "^1\n",
            "1 ||",
        ),
    ],
)
def test_anything_npm_would_take_for_something_else_is_no_range(version: str) -> None:
    with pytest.raises(ValueError, match="is no npm version range"):
        specifier(version)
