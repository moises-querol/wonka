"""uv chooses the Python packages, building nothing, and PyPI says what they are."""

from __future__ import annotations

from collections.abc import Sequence, Set
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from subprocess import TimeoutExpired
from typing import Any

import pytest
from fake_uv import FakePypi, FakeUv, Pin, sha256
from helpers import PYTHON_DEFAULTS, configure

from wonka import environment
from wonka.dependencies import pypi
from wonka.dependencies.checks import Resolved
from wonka.dependencies.python import specifier
from wonka.dependencies.resolution import Request
from wonka.dependencies.resolver import Outcome, resolve
from wonka.dependencies.uv_files import PLACEHOLDER

MANIFEST = '[project]\nname = "app"  # ours\nversion = "1"\n'
OLD = Pin("idna", "3.4")
HTTPX = Pin("httpx", "0.28.1", ("py3-none-any.whl", "sdist.tar.gz"))
SOURCE = Pin("docopt", "0.6.2", ("sdist.tar.gz",))
NEEDED = Pin("needed", "1", needed_by="docopt")
ALLOWED = "--no-binary-package=docopt"
LOCK = "version = 1\n" + OLD.entry()
BASE = {"pyproject.toml": MANIFEST, "uv.lock": LOCK}
ADD = ["uv", "add", "--no-sync", "--no-build"]
DRY_RUN = [
    *("uv", "sync", "--frozen", "--dry-run", "--no-build"),
    "--no-install-workspace",
]
NOT_BUILT = (
    "error: Distribution `{}==1 @ registry+https://pypi.org/simple` can't be "
    "installed because it is marked as `--no-build` but has no binary distribution"
)


@pytest.fixture
def uv(monkeypatch: pytest.MonkeyPatch) -> FakeUv:
    fake = FakeUv([HTTPX])
    monkeypatch.setattr(environment.sandbox, "install", fake)
    return fake


@pytest.fixture
def pypi_answers(monkeypatch: pytest.MonkeyPatch) -> FakePypi:
    fake = FakePypi({"httpx/0.28.1": HTTPX.listed()})
    monkeypatch.setattr(pypi, "releases", fake.releases)
    return fake


def add(
    tmp_path: Path,
    *requests: Request,
    base: dict[str, str] = BASE,
    folder: str = ".",
    builds: Set[str] = frozenset(),
) -> Outcome:
    wanted = requests or (Request("httpx", ">=0.28", folder, development=False),)
    toolchain = replace(PYTHON_DEFAULTS, folder=folder)
    return resolve(base.get, (toolchain,), wanted, tmp_path, builds)


def only(outcome: Outcome) -> Resolved:
    (facts,) = outcome.facts.values()
    return facts


def without_limit(command: Sequence[str]) -> list[str]:
    """Return a command without the options on age, which hold the time."""
    kept, words = [], iter(command)
    for word in words:
        if word.startswith("--exclude-newer"):
            next(words)
        else:
            kept.append(word)
    return kept


@pytest.mark.usefixtures("pypi_answers")
def test_uv_adds_the_requests_to_the_base_files_and_builds_nothing(
    tmp_path: Path, uv: FakeUv
) -> None:
    outcome = add(
        tmp_path,
        Request("httpx", ">=0.28, <1", ".", development=False),
        Request("ruff", "0.9", ".", development=True),
        Request("mypy", "", ".", development=True),
    )

    assert [without_limit(command) for command in uv.commands] == [
        [*ADD, "--", "httpx>=0.28,<1"],
        [*ADD, "--dev", "--", "ruff==0.9", "mypy"],
        ["uv", "lock", "--no-build"],
        DRY_RUN,
    ]
    assert outcome.files["uv.lock"] == LOCK + HTTPX.entry()
    assert outcome.files["pyproject.toml"].startswith(MANIFEST)
    assert not (tmp_path / "resolving").exists()


@pytest.mark.usefixtures("pypi_answers")
def test_a_locked_package_newer_than_the_limit_is_not_replaced(
    tmp_path: Path, uv: FakeUv
) -> None:
    now = datetime.now(UTC)
    fresh = replace(OLD, name="fresh", uploaded=now.isoformat())
    unknown = OLD.entry().replace("idna", "unknown").replace("upload-time", "other")
    local = '\n[[package]]\nname = "app"\nsource = { virtual = "." }\n'

    add(tmp_path, base=BASE | {"uv.lock": LOCK + fresh.entry() + unknown + local})

    command = uv.commands[0]
    limit = datetime.fromisoformat(command[command.index("--exclude-newer") + 1])
    assert abs(now - limit - timedelta(days=7)) < timedelta(minutes=1)
    exempt = [
        command[place + 1].partition("=")[0]
        for place, word in enumerate(command)
        if word == "--exclude-newer-package"
    ]
    assert exempt == ["fresh", "unknown"]
    assert command.index("--") > command.index("--exclude-newer-package")


@pytest.mark.usefixtures("pypi_answers")
@pytest.mark.parametrize(
    "own",
    [
        {"pyproject.toml": f'{MANIFEST}[tool.uv]\nexclude-newer = "2025-01-01"\n'},
        {"uv.toml": 'exclude-newer = "2025-01-01"\n'},
        None,
    ],
)
def test_a_project_or_operator_that_decides_the_age_gets_no_limit(
    tmp_path: Path, uv: FakeUv, own: dict[str, str] | None
) -> None:
    if own is None:
        configure("[dependencies]\nmin_age_days = 0\n")

    add(tmp_path, base=BASE | (own or {}))

    assert uv.commands == [[*ADD, "--", "httpx>=0.28"], DRY_RUN]


@pytest.mark.usefixtures("pypi_answers")
def test_a_request_only_a_new_release_meets_is_tried_without_the_limit(
    tmp_path: Path, uv: FakeUv
) -> None:
    uv.failures = [("--exclude-newer", "No solution found")]

    outcome = add(tmp_path)

    assert uv.commands[1:] == [[*ADD, "--", "httpx>=0.28"], DRY_RUN]
    assert outcome.files["pyproject.toml"].count("httpx") == 1


@pytest.mark.parametrize(
    ("output", "reason"),
    [
        (
            "error: Distribution `app @ editable+.` can't be installed because it is "
            "marked as `--no-build` but has no binary distribution",
            "uv would have to build app .* `dynamic`",
        ),
        ("error: No solution found", "could not add the packages: error: No solution"),
    ],
)
def test_a_request_uv_cannot_answer_says_why(
    tmp_path: Path, uv: FakeUv, output: str, reason: str
) -> None:
    uv.failures = [("add", output), ("add", output)]

    with pytest.raises(ValueError, match=reason):
        add(tmp_path)

    assert not (tmp_path / "resolving").exists()


def test_a_request_that_takes_too_long_says_so(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def hangs(*args: object) -> None:
        raise TimeoutExpired("podman", 1)

    monkeypatch.setattr(environment.sandbox, "install", hangs)

    with pytest.raises(ValueError, match="uv add did not finish within"):
        add(tmp_path)


def test_the_facts_of_a_package_that_passes(
    tmp_path: Path, uv: FakeUv, pypi_answers: FakePypi
) -> None:
    facts = only(add(tmp_path))

    assert facts.released == datetime(2020, 1, 1, 10, tzinfo=UTC)
    assert facts.from_public_registry is True
    assert facts.hash_verified is True
    assert facts.has_wheel is True
    assert facts.runs_code is False
    assert facts.withdrawn is False
    assert pypi_answers.paths == ["/pypi/httpx/0.28.1/json"]


@pytest.mark.parametrize(
    ("answer", "expected"),
    [
        (
            HTTPX.listed(upload_time_iso_8601="2026-05-01T00:00:00Z"),
            {"released": datetime(2026, 5, 1, tzinfo=UTC), "hash_verified": True},
        ),
        (
            HTTPX.listed(digests={"sha256": "0" * 64}),
            {"hash_verified": False},
        ),
        (
            HTTPX.listed(url="https://files.pythonhosted.org/other.whl"),
            {"hash_verified": False, "released": None},
        ),
        (HTTPX.listed(yanked=True), {"withdrawn": True, "hash_verified": True}),
        (404, {"hash_verified": False, "released": None}),
        (503, {"hash_verified": None, "released": None, "has_wheel": True}),
    ],
)
def test_the_facts_follow_what_pypi_lists(
    tmp_path: Path,
    uv: FakeUv,
    pypi_answers: FakePypi,
    answer: dict[str, Any] | int,
    expected: dict[str, object],
) -> None:
    pypi_answers.answers["httpx/0.28.1"] = answer

    facts = only(add(tmp_path))

    assert {name: getattr(facts, name) for name in expected} == expected


@pytest.mark.parametrize(
    ("pin", "asked"),
    [
        (replace(HTTPX, index="https://evil.example/simple"), False),
        (replace(HTTPX, index="https://pypi.org/simple/../x"), False),
        (replace(HTTPX, host="https://evil.example"), True),
    ],
)
def test_another_index_or_file_host_is_not_the_public_registry(
    tmp_path: Path, uv: FakeUv, pypi_answers: FakePypi, pin: Pin, asked: bool
) -> None:
    uv.gains = [pin]

    facts = only(add(tmp_path))

    assert facts.from_public_registry is False
    assert facts.hash_verified is False
    assert bool(pypi_answers.paths) is asked


@pytest.mark.usefixtures("pypi_answers")
def test_a_package_whose_wheels_do_not_fit_the_image_would_be_built(
    tmp_path: Path, uv: FakeUv
) -> None:
    uv.failures = [
        ("uv sync", NOT_BUILT.format("other")),
        ("uv sync", NOT_BUILT.format("httpx")),
    ]

    facts = only(add(tmp_path))

    assert (facts.has_wheel, facts.runs_code) == (False, True)
    assert uv.commands[-1] == [
        *DRY_RUN,
        "--no-install-package=httpx",
        "--no-install-package=other",
    ]


@pytest.mark.usefixtures("pypi_answers")
def test_no_word_from_uv_on_the_wheels_leaves_them_unknown(
    tmp_path: Path, uv: FakeUv
) -> None:
    uv.failures = [("uv sync", "error: something else")]

    facts = only(add(tmp_path))

    assert (facts.has_wheel, facts.runs_code) == (None, None)


def built(uv: FakeUv) -> list[list[str]]:
    return [command for command in uv.commands if command[1] == "pip"]


def test_a_new_package_without_a_wheel_is_shown_and_not_built(
    tmp_path: Path, uv: FakeUv, pypi_answers: FakePypi
) -> None:
    uv.gains = [SOURCE, NEEDED]
    pypi_answers.answers["docopt/0.6.2"] = SOURCE.listed()

    outcome = add(tmp_path)

    facts = only(outcome)
    assert facts.package.name == "docopt"
    assert (facts.needs_build, facts.has_wheel, facts.runs_code) == (True, False, True)
    assert (facts.from_public_registry, facts.hash_verified) == (True, True)
    assert built(uv) == []
    allowing = [command for command in uv.commands if ALLOWED in command]
    assert [command[1] for command in allowing] == ["add", "lock"]
    assert ["uv", "lock", "--check", "--no-build"] in uv.commands
    assert "dependency-metadata" not in outcome.files["pyproject.toml"]


@pytest.mark.usefixtures("pypi_answers")
def test_an_accepted_build_tells_what_the_package_needs(
    tmp_path: Path, uv: FakeUv
) -> None:
    uv.gains = [SOURCE, NEEDED]
    digest = only(add(tmp_path)).package.digest
    uv.commands.clear()
    base = BASE | {".python-version": "# ours\n3.12\n"}

    outcome = add(tmp_path, base=base, builds={digest})

    facts = {item.name: fact for item, fact in outcome.facts.items()}
    assert set(facts) == {"docopt", "needed"}
    assert not any(fact.needs_build for fact in facts.values())
    assert built(uv) == [
        [
            *("uv", "pip", "install", "--no-config", "--no-deps", "--require-hashes"),
            *("--only-binary=:all:", "--no-binary=docopt"),
            *("--default-index=https://pypi.org/simple", "--target=built"),
            *("--python=3.12", "-r", "requirements.txt"),
        ]
    ]


@pytest.mark.usefixtures("pypi_answers")
def test_the_build_gets_only_the_accepted_package_by_its_hash(
    tmp_path: Path, uv: FakeUv
) -> None:
    uv.gains = [SOURCE]
    digest = only(add(tmp_path)).package.digest
    uv.failures = [("uv pip", "error: the build failed")]

    with pytest.raises(ValueError, match=r"not build docopt 0\.6\.2.*build failed"):
        add(tmp_path, builds={digest})

    (pinned,) = (sha256(SOURCE.url(file)) for file in SOURCE.files)
    assert uv.seen == {"requirements.txt": f"docopt==0.6.2 --hash=sha256:{pinned}\n"}


@pytest.mark.usefixtures("pypi_answers")
def test_a_build_accepted_for_another_package_builds_nothing(
    tmp_path: Path, uv: FakeUv
) -> None:
    uv.gains = [SOURCE]
    other = replace(SOURCE, host="https://evil.example")
    digest = only(add(tmp_path)).package.digest
    uv.gains = [other]

    assert only(add(tmp_path, builds={digest})).needs_build
    assert built(uv) == []


@pytest.mark.usefixtures("pypi_answers")
def test_a_locked_package_without_a_wheel_does_not_stop_others(
    tmp_path: Path, uv: FakeUv
) -> None:
    base = BASE | {"uv.lock": LOCK + SOURCE.entry()}
    uv.gains = [HTTPX, SOURCE]

    outcome = add(tmp_path, base=base)

    assert only(outcome).package.name == "httpx"
    assert only(outcome).needs_build is False
    assert built(uv) == []
    assert ALLOWED in uv.commands[0]
    assert outcome.files["uv.lock"] == base["uv.lock"] + HTTPX.entry()


def test_a_package_from_elsewhere_than_a_registry_is_never_allowed_a_build(
    tmp_path: Path, uv: FakeUv
) -> None:
    uv.gains = [SOURCE]
    sources = '[tool.uv.sources]\ndocopt = { git = "https://example.com/x" }\n'

    with pytest.raises(ValueError, match="without building docopt"):
        add(tmp_path, base=BASE | {"pyproject.toml": MANIFEST + sources})

    assert not any(ALLOWED in command for command in uv.commands)


@pytest.mark.usefixtures("pypi_answers")
def test_a_computed_version_is_fixed_only_while_uv_runs(
    tmp_path: Path, uv: FakeUv
) -> None:
    member = '\n[[package]]\nname = "lib"\nsource = { editable = "lib" }\n'
    root = member.replace("lib", "app", 1).replace("lib", ".")
    base = {
        "pyproject.toml": '[project]\nname = "app"\ndynamic = ["version"]\n',
        "lib/pyproject.toml": '[project]\nname = "lib"\ndynamic = ["version"]\n',
        "uv.lock": LOCK + member + root,
    }

    outcome = add(tmp_path, base=base)

    assert uv.seen["pyproject.toml"].count(PLACEHOLDER) == 1
    assert uv.seen["lib/pyproject.toml"].count(PLACEHOLDER) == 1
    assert uv.seen["uv.lock"].count(PLACEHOLDER) == 2
    assert set(outcome.files) == {"pyproject.toml", "uv.lock"}
    assert outcome.files["pyproject.toml"].startswith(base["pyproject.toml"])
    assert outcome.files["uv.lock"] == base["uv.lock"] + HTTPX.entry()


@pytest.mark.usefixtures("pypi_answers")
def test_uv_sees_the_workspace_and_the_folders_above_but_nothing_else(
    tmp_path: Path, uv: FakeUv
) -> None:
    member = '\n[[package]]\nname = "lib"\nsource = { editable = "lib" }\n'
    base = {
        "uv.toml": "offline = false\n",
        "api/pyproject.toml": MANIFEST,
        "api/uv.lock": LOCK + member,
        "api/lib/pyproject.toml": '[project]\nname = "lib"\n',
        "api/.python-version": "3.12\n",
        "api/app.py": "print()\n",
        "web/package.json": "{}",
    }

    outcome = add(tmp_path, base=base, folder="api")

    assert set(uv.seen) == set(base) - {"api/app.py", "web/package.json"}
    assert set(outcome.files) == {"api/pyproject.toml", "api/uv.lock"}


def test_a_project_outside_the_repository_is_an_error(
    tmp_path: Path, uv: FakeUv
) -> None:
    outside = '\n[[package]]\nname = "lib"\nsource = { editable = "../lib" }\n'

    with pytest.raises(ValueError, match=r"\.\./lib is outside the repository"):
        add(tmp_path, base=BASE | {"uv.lock": LOCK + outside})

    assert uv.commands == []


@pytest.mark.parametrize(
    ("version", "expected"),
    [
        ("", ""),
        ("1.2", "==1.2"),
        (">=1.2,<2", ">=1.2,<2"),
        ("~=1.4 !=1.4.2", "~=1.4,!=1.4.2"),
        ("== 1.*", "==1.*"),
        ("2.0rc1", "==2.0rc1"),
    ],
)
def test_a_range_is_written_as_python_does(version: str, expected: str) -> None:
    assert specifier(version) == expected


@pytest.mark.parametrize(
    "version", ["^1", "~1", "=1", "--pre", ">=1 --index-url=x", "1 ; x", "@ https://x"]
)
def test_anything_else_is_no_range(version: str) -> None:
    with pytest.raises(ValueError, match="no Python version range"):
        specifier(version)
