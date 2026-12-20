"""cargo chooses the crates, compiling none, and crates.io vouches for them."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fake_cargo import Crate, FakeCargo, FakeCrates, archive_path
from helpers import RUST_DEFAULTS, configure

from wonka import environment
from wonka.config import DependencySettings
from wonka.dependencies import crates
from wonka.dependencies.cargo import specifier
from wonka.dependencies.checks import Resolved, check_packages
from wonka.dependencies.resolution import Request
from wonka.dependencies.resolver import Outcome, resolve

OLD = Crate("old", "1.0.0")
REGEX = Crate("regex", "1.10.0")
MEMCHR = Crate("memchr", "2.7.0", files=("build.rs",))
MANIFEST = '[package]\nname = "app"\nversion = "0.1.0"\n\n[dependencies]\nold = "1"\n'
LOCK = 'version = 4\n\n[[package]]\nname = "app"\nversion = "0.1.0"\n' + OLD.entry
BASE = {"Cargo.toml": MANIFEST, "Cargo.lock": LOCK}
SECRET = "hunter2"
MIN_AGE = "CARGO_REGISTRY_GLOBAL_MIN_PUBLISH_AGE"


@pytest.fixture
def cargo_runs(monkeypatch: pytest.MonkeyPatch) -> FakeCargo:
    fake = FakeCargo([REGEX])
    monkeypatch.setattr(environment.sandbox, "install", fake)
    return fake


@pytest.fixture
def registry(monkeypatch: pytest.MonkeyPatch) -> FakeCrates:
    fake = FakeCrates()
    for crate in (OLD, REGEX, MEMCHR):
        fake.publish(crate)
    monkeypatch.setattr(crates, "releases", fake.releases)
    monkeypatch.setattr(crates, "versions", fake.versions)
    return fake


def ask(name: str = "regex", version: str = "1.10", **fields: bool) -> Request:
    return Request(name, version, ".", development=fields.get("development", False))


def add(
    tmp_path: Path,
    *requests: Request,
    base: dict[str, str] = BASE,
    folder: str = ".",
) -> Outcome:
    def read(path: str) -> str | None:
        """Read a file, or the folders of one, as the base branch's reader does."""
        if not path.endswith("/"):
            return base.get(path)
        start = path.removeprefix("/")
        below = [name.removeprefix(start) for name in base if name.startswith(start)]
        names = {name.split("/")[0] for name in below if "/" in name}
        return "\n".join(sorted(names)) or None

    wanted = [replace(item, folder=folder) for item in requests or (ask(),)]
    return resolve(read, (replace(RUST_DEFAULTS, folder=folder),), wanted, tmp_path)


def only(outcome: Outcome) -> Resolved:
    (facts,) = outcome.facts.values()
    return facts


def failed(resolved: Resolved) -> list[str]:
    (checked,) = check_packages(
        [resolved], DependencySettings(), [], None, frozenset(), datetime.now(UTC)
    )
    return [failure.name for failure in checked.failures]


def now() -> str:
    return datetime.now(UTC).isoformat()


@pytest.mark.usefixtures("registry")
def test_cargo_adds_the_requests_to_the_base_files(
    tmp_path: Path, cargo_runs: FakeCargo
) -> None:
    cargo_runs.gains = [REGEX, MEMCHR]

    outcome = add(
        tmp_path,
        ask(version=">=1.5, <2"),
        ask("memchr", "", development=True),
        ask("old", "1.0", development=True),
    )

    assert cargo_runs.commands == [
        # `old` runs already, so it gains no entry for development.
        ["cargo", "add", "--package=app", "regex@>=1.5, <2", "old@1.0"],
        ["cargo", "add", "--package=app", "--dev", "memchr@2.7.0"],
        ["cargo", "update", "--workspace"],
    ]
    assert cargo_runs.variables[0] == {
        "CARGO_HOME": "/tmp/cargo",  # noqa: S108
        "CARGO_TERM_COLOR": "never",
        "RUSTUP_AUTO_INSTALL": "0",
        MIN_AGE: "7 days",
    }
    assert cargo_runs.seen == {
        **BASE,
        ".cargo/config.toml": "",
        "src/lib.rs": "",
    }
    assert set(outcome.files) == {"Cargo.toml", "Cargo.lock"}
    assert outcome.files["Cargo.lock"] == LOCK + REGEX.entry + MEMCHR.entry
    facts = {item.package.name: item for item in outcome.facts.values()}
    assert {name: item.runs_code for name, item in facts.items()} == {
        "regex": False,
        "memchr": True,
    }
    assert [failed(item) for item in facts.values()] == [[], []]
    assert not (tmp_path / "resolving").exists()


def test_no_range_means_the_newest_version_to_prefer(
    tmp_path: Path, cargo_runs: FakeCargo, registry: FakeCrates
) -> None:
    registry.publish(Crate("regex", "1.11.0"), rust_version="1.90")
    registry.publish(Crate("regex", "1.12.0"), yanked=True)
    registry.publish(Crate("regex", "1.13.0-rc.1"))
    registry.publish(Crate("regex", "1.14.0"), at=now())
    base = BASE | {"rust-toolchain.toml": '[toolchain]\nchannel = "1.85.0"\n'}

    add(tmp_path, ask(version=""), base=base)
    base["Cargo.toml"] = MANIFEST.replace("\n\n", '\nrust-version = "1.90"\n\n', 1)
    add(tmp_path, ask(version=""), base=base)
    configure("[dependencies]\nmin_age_days = 0\n")
    add(tmp_path, ask(version=""), base=base)

    asked = [command[-1] for command in cargo_runs.commands if command[1] == "add"]
    assert asked == ["regex@1.10.0", "regex@1.11.0", "regex@1.14.0"]
    assert MIN_AGE not in cargo_runs.variables[-1]


@pytest.mark.usefixtures("cargo_runs")
def test_a_crate_with_only_new_versions_is_too_new(
    tmp_path: Path, cargo_runs: FakeCargo, registry: FakeCrates
) -> None:
    fresh = Crate("fresh", "0.1.0+build")
    registry.publish(fresh, at=now())
    cargo_runs.gains = [fresh]

    facts = only(add(tmp_path, ask("fresh", "")))

    assert cargo_runs.commands[0][-1] == "fresh@0.1.0"
    assert failed(facts) == ["too_new"]


@pytest.mark.usefixtures("registry")
def test_no_range_shares_the_version_another_crate_brought(
    tmp_path: Path, cargo_runs: FakeCargo
) -> None:
    shared = Crate("memchr", "2.5.0")

    add(
        tmp_path,
        ask("memchr", ""),
        base=BASE | {"Cargo.lock": LOCK + shared.entry},
    )

    assert cargo_runs.commands[0][-1] == "memchr@2.5.0"


def test_a_requested_crate_that_is_too_new_moves_to_an_older_version(
    tmp_path: Path, cargo_runs: FakeCargo, registry: FakeCrates
) -> None:
    newest = Crate("regex", "1.11.0")
    registry.publish(Crate("regex", "1.9.0"))
    registry.publish(newest, at=now())
    cargo_runs.gains, cargo_runs.known = [newest], [newest, REGEX]

    outcome = add(tmp_path)

    assert cargo_runs.commands[-1] == [
        *("cargo", "update", "--precise=1.10.0", "regex@1.11.0"),
    ]
    assert only(outcome).package.version == "1.10.0"


def test_a_version_that_cannot_move_shows_as_too_new(
    tmp_path: Path, cargo_runs: FakeCargo, registry: FakeCrates
) -> None:
    newest = Crate("regex", "1.11.0")
    registry.publish(newest, at=now())
    cargo_runs.gains = [newest]
    cargo_runs.failures = [("--precise=1.10.0", "error: no\n")]

    assert failed(only(add(tmp_path))) == ["too_new"]


@pytest.mark.usefixtures("registry")
def test_a_request_only_a_new_version_meets_is_tried_without_the_limit(
    tmp_path: Path, cargo_runs: FakeCargo
) -> None:
    cargo_runs.failures = [(MIN_AGE, "error: too new\n")]

    add(tmp_path)

    limited = [MIN_AGE in variables for variables in cargo_runs.variables]
    assert limited == [True, False, False]


@pytest.mark.parametrize(
    ("output", "reason"),
    [
        (
            'error: failed to select a version for the requirement `regex = "^9"`\n'
            f"candidate versions found\nlocation searched: https://x:{SECRET}@a.b/\n",
            "could not add `regex@1.10`: failed to select a version for the "
            'requirement `regex = "^9"`. Comment',
        ),
        (
            "error: package `regex v1` cannot be built: it requires rustc 1.85\n",
            "`regex@1.10`: requires rustc 1.85. Comment",
        ),
        (
            f"error: failed to load source for {SECRET}\n",
            "could not add `regex@1.10`. Comment",
        ),
    ],
)
@pytest.mark.usefixtures("registry")
def test_an_error_repeats_only_what_holds_no_secret(
    tmp_path: Path,
    cargo_runs: FakeCargo,
    output: str,
    reason: str,
    caplog: pytest.LogCaptureFixture,
) -> None:
    cargo_runs.failures = [("add", output), ("add", output)]

    with pytest.raises(ValueError, match="cargo could not add") as raised:
        add(tmp_path)

    assert reason in str(raised.value)
    assert SECRET not in f"{raised.value}{caplog.text}"


def test_a_crate_crates_io_does_not_have_is_an_error(
    tmp_path: Path, cargo_runs: FakeCargo, registry: FakeCrates
) -> None:
    with pytest.raises(ValueError, match=r"crates\.io has no crate none"):
        add(tmp_path, ask("none"))

    assert cargo_runs.commands == []


@pytest.mark.parametrize(
    ("change", "names"),
    [
        (lambda entry: entry.replace(REGEX.checksum, "0" * 64), ["no_hash"]),
        (
            lambda entry: entry.replace(f'checksum = "{REGEX.checksum}"\n', ""),
            ["no_hash"],
        ),
        (
            lambda entry: entry.replace(crates.SOURCE, "git+https://git.example/x#1"),
            ["bad_date", "other_source", "no_hash", "unknown_code", "no_osv"],
        ),
        (
            lambda entry: entry.replace(crates.SOURCE, "registry+https://corp.example"),
            ["bad_date", "other_source", "no_hash", "unknown_code", "no_osv"],
        ),
    ],
)
@pytest.mark.usefixtures("registry")
def test_a_crate_from_elsewhere_or_with_another_checksum_fails(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    cargo_runs: FakeCargo,
    change: Callable[[str], str],
    names: list[str],
) -> None:
    class Changed(Crate):
        @property
        def entry(self) -> str:
            return change(REGEX.entry)

    cargo_runs.gains = [Changed("regex", "1.10.0")]

    found = failed(only(add(tmp_path)))

    assert [name for name in names if name != "no_osv"] == [
        name for name in found if name != "no_osv"
    ]


def test_a_yanked_version_is_withdrawn(
    tmp_path: Path, cargo_runs: FakeCargo, registry: FakeCrates
) -> None:
    yanked = Crate("regex", "1.11.0")
    registry.publish(yanked, yanked=True)
    cargo_runs.gains = [yanked]

    assert failed(only(add(tmp_path))) == ["withdrawn"]


def test_a_registry_that_does_not_answer_leaves_the_facts_unknown(
    tmp_path: Path, cargo_runs: FakeCargo, registry: FakeCrates
) -> None:
    registry.answers[archive_path(REGEX)] = 403

    facts = only(add(tmp_path))

    assert facts.hash_verified is None
    assert failed(facts) == ["bad_date", "no_hash", "unknown_code"]


@pytest.mark.usefixtures("registry")
def test_only_the_addresses_of_registries_reach_cargo(
    tmp_path: Path, cargo_runs: FakeCargo
) -> None:
    config = (
        '[registries.corp]\nindex = "sparse+https://corp.example/"\n'
        f'token = "{SECRET}"\ncredential-provider = ["/bin/run"]\n'
        f'[registry]\ndefault = "corp"\ntoken = "{SECRET}"\n'
        '[build]\nrustc = "x"\nrustc-wrapper = "x"\n[credential-alias]\na = ["x"]\n'
        '[http]\nproxy = "x"\n[net]\ngit-fetch-with-cli = true\n'
    )
    base = {f"core/{name}": text for name, text in BASE.items()}

    add(
        tmp_path,
        base=base | {".cargo/config.toml": config, "rust-toolchain": "1.60"},
        folder="core",
    )

    assert cargo_runs.seen == {
        **base,
        "core/.cargo/config.toml": '[registries."corp"]\n'
        'index = "sparse+https://corp.example/"\n',
        "core/src/lib.rs": "",
    }


@pytest.mark.usefixtures("registry")
def test_a_workspace_brings_its_manifests_and_empty_code(
    tmp_path: Path, cargo_runs: FakeCargo
) -> None:
    member = '[package]\nname = "{}"\nversion = "0.1.0"\n'
    manifest = (
        MANIFEST + 'near = { path = "libs/near" }\n'
        "[target.'cfg(unix)'.build-dependencies]\nunixy = { path = \"unixy\" }\n"
        '[workspace]\nmembers = ["crates/*", "tool"]\n'
        '[workspace.dependencies]\nregex = "1.10"\n'
        '[lib]\npath = "lib.rs"\n[[bin]]\nname = "run"\n'
        '[[bench]]\nname = "fast"\npath = "perf/fast.rs"\n[[test]]\nname = "all"\n'
    )
    base = {
        "Cargo.toml": manifest,
        "Cargo.lock": LOCK,
        "crates/a/Cargo.toml": member.format("a") + 'links = "z"\n',
        "crates/b/Cargo.toml": member.format("b"),
        "crates/notes/README.md": "",
        "tool/Cargo.toml": member.format("tool"),
        "libs/near/Cargo.toml": member.format("near"),
        "unixy/Cargo.toml": member.format("unixy"),
        "other/Cargo.toml": member.format("other"),
    }

    outcome = add(tmp_path, ask(version=""), base=base)

    expected = {name for name in base if not name.startswith(("other", "crates/notes"))}
    code = {"lib.rs", "src/lib.rs", "src/bin/run.rs", "perf/fast.rs", "tests/all.rs"}
    code |= {"crates/a/src/lib.rs", "crates/a/build.rs", "crates/b/src/lib.rs"}
    code |= {"tool/src/lib.rs", "libs/near/src/lib.rs", "unixy/src/lib.rs"}
    assert set(cargo_runs.seen) == {*expected, *code, ".cargo/config.toml"}
    assert all(not cargo_runs.seen[path] for path in code)
    # The workspace has the crate's range, so the package takes it from there.
    assert cargo_runs.commands[0][-1] == "regex"
    assert "regex = { workspace = true }" in outcome.files["Cargo.toml"]


@pytest.mark.usefixtures("registry")
def test_a_folder_the_workspace_above_leaves_out_stands_alone(
    tmp_path: Path, cargo_runs: FakeCargo
) -> None:
    base = {f"fuzz/{name}": text for name, text in BASE.items()}
    base["Cargo.toml"] = '[workspace]\nexclude = ["fuzz"]\n'

    assert set(add(tmp_path, base=base, folder="fuzz").files) == {
        "fuzz/Cargo.toml",
        "fuzz/Cargo.lock",
    }


@pytest.mark.parametrize(
    ("files", "reason"),
    [
        ({"core/Cargo.toml": '[workspace]\nmembers = ["a"]\n'}, "only a workspace"),
        (
            {"core/Cargo.toml": f'{MANIFEST}[workspace]\nmembers = ["a/**"]\n'},
            "core/Cargo.toml cannot be read",
        ),
        (
            {"core/Cargo.toml": f'{MANIFEST}x = {{ path = "../../x" }}\n'},
            "../../x is outside the repository",
        ),
        (
            {"Cargo.toml": '[workspace]\nmembers = ["core"]\n'},
            "core lies in the workspace of Cargo.toml",
        ),
        (
            {"core/Cargo.toml": '[package]\nname = "a"\nworkspace = "../w"\n'},
            "belongs to another folder's workspace",
        ),
        (
            {".cargo/config.toml": '[source.crates-io]\nreplace-with = "x"\n'},
            r"\.cargo/config\.toml sets source",
        ),
        ({"core/.cargo/config": 'paths = ["x"]\n'}, "sets paths"),
        ({".cargo/config.toml": 'include = "x.toml"\n'}, "sets include"),
        (
            {".cargo/config.toml": "[patch.crates-io]\nx = { path = 'x' }\n"},
            "sets patch",
        ),
        (
            {".cargo/config.toml": '[resolver]\nlockfile-path = "x"\n'},
            "sets resolver",
        ),
        (
            {"core/Cargo.toml": f'{MANIFEST}regex = {{ git = "https://x" }}\n'},
            "regex is there already, with a git entry",
        ),
        ({"core/Cargo.lock": "version = ["}, r"Cargo\.lock cannot be read"),
    ],
)
@pytest.mark.usefixtures("registry")
def test_a_project_wonka_does_not_change_is_refused_before_cargo_runs(
    tmp_path: Path, cargo_runs: FakeCargo, files: dict[str, str], reason: str
) -> None:
    base = {f"core/{name}": text for name, text in BASE.items()} | files

    with pytest.raises(ValueError, match=reason):
        add(tmp_path, base=base, folder="core")

    assert cargo_runs.commands == []


@pytest.mark.usefixtures("registry")
def test_a_change_of_more_than_the_dependencies_is_refused(
    tmp_path: Path, cargo_runs: FakeCargo
) -> None:
    cargo_runs.edit = lambda text: f'{text}\n[profile.dev]\nopt-level = "s"\n'

    with pytest.raises(ValueError, match=r"changed more of Cargo\.toml"):
        add(tmp_path)


def test_the_date_decides_whatever_cargo_chose(
    tmp_path: Path, cargo_runs: FakeCargo, registry: FakeCrates
) -> None:
    lately = datetime.now(UTC) - timedelta(days=2)
    registry.publish(Crate("itoa", "1.0.0"), at=lately.isoformat())
    cargo_runs.gains = [REGEX, Crate("itoa", "1.0.0")]

    facts = add(tmp_path).facts.values()

    assert {item.package.name: failed(item) for item in facts} == {
        "regex": [],
        "itoa": ["too_new"],
    }


@pytest.mark.parametrize(
    "version",
    [
        *("latest", "v1.2", "==1.2", "~=1.2", "!=1.2", "1.x", "1.2.*.*", "01.2"),
        *("1.2 1.3", ">=1.2 <2", "1.2,", "1.2 || 1.3", "1.2.3.4", "1.2+x"),
        *("https://x", "../x", "1.2 --git=x", "1.2/feature", "^*", "1.2\n"),
    ],
)
def test_anything_but_a_cargo_range_is_refused(version: str) -> None:
    with pytest.raises(ValueError, match="is no cargo version range"):
        specifier(version)
