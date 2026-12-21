"""Wonka finds what is new in the lock files itself, whatever a resolver says."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from fake_dependencies import FakeRegistry, locked, package
from helpers import PYTHON_DEFAULTS

from wonka.dependencies.checks import Resolved
from wonka.dependencies.resolution import Request, Resolution
from wonka.dependencies.resolver import (
    RESOLVERS,
    Outcome,
    digest,
    resolve,
)
from wonka.toolchain import PYTHON

BASE = {"uv.lock": "version = 1\n" + locked("h11", "0.15.0")}
HTTPX = Request("httpx", "", ".", development=False)


@pytest.fixture(autouse=True)
def issue_folder(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.chdir(tmp_path)
    return tmp_path


def _resolve(monkeypatch: pytest.MonkeyPatch, answer: Callable[..., object]) -> Outcome:
    monkeypatch.setitem(RESOLVERS, PYTHON, answer)
    return resolve(BASE.get, (PYTHON_DEFAULTS,), (HTTPX,), Path.cwd())


@pytest.mark.parametrize("fails", [False, True])
def test_the_resolver_gets_an_empty_folder_that_is_removed_again(
    monkeypatch: pytest.MonkeyPatch, issue_folder: Path, fails: bool
) -> None:
    stale = issue_folder / "resolving" / "left"
    stale.mkdir(parents=True)
    seen = []

    def answer(*args: Any) -> Resolution:
        folder = args[3]
        seen.append((folder.parent, list(folder.iterdir())))
        (folder / "uv.lock").write_text("", encoding="utf-8")
        if fails:
            raise ValueError("uv stopped")
        return FakeRegistry().resolve(*args)

    if fails:
        with pytest.raises(ValueError, match="uv stopped"):
            _resolve(monkeypatch, answer)
    else:
        _resolve(monkeypatch, answer)

    assert seen == [(issue_folder, [])]
    assert not (issue_folder / "resolving").exists()


def _changed(
    change: Callable[[Resolution], Resolution],
) -> Callable[..., Resolution]:
    return lambda *args: change(FakeRegistry().resolve(*args))


def test_every_package_the_lock_file_gains_is_found(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    outcome = _resolve(monkeypatch, FakeRegistry().resolve)

    assert [(a.file, a.package.name, a.earlier) for a in outcome.additions] == [
        ("uv.lock", "h11", ("0.15.0",)),
        ("uv.lock", "httpx", ()),
    ]
    assert set(outcome.facts) == {
        package("httpx", "0.28.1"),
        package("h11", "0.16.0"),
    }
    assert outcome.inputs["uv.lock"] == digest(BASE["uv.lock"])
    assert outcome.inputs["uv.toml"] is None


def test_a_package_the_resolver_keeps_quiet_about_is_refused(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    quiet = _changed(
        lambda found: replace(
            found, packages=[p for p in found.packages if p.package.name == "httpx"]
        )
    )

    with pytest.raises(ValueError, match=r"do not match .* gains: h11 0\.16\.0"):
        _resolve(monkeypatch, quiet)


@pytest.mark.parametrize(
    "extra", [package("evil", "6.6.6"), replace(package("h11", "0.16.0"), source="x")]
)
def test_facts_on_another_package_are_refused(
    monkeypatch: pytest.MonkeyPatch, extra: object
) -> None:
    more = _changed(
        lambda found: replace(
            found,
            packages=[*found.packages, Resolved(extra)],  # type: ignore[arg-type]
        )
    )

    with pytest.raises(ValueError, match="do not match"):
        _resolve(monkeypatch, more)


def test_two_answers_on_one_package_are_refused(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    twice = _changed(
        lambda found: replace(
            found,
            packages=[*found.packages, replace(found.packages[0], runs_code=True)],
        )
    )

    with pytest.raises(ValueError, match="two answers"):
        _resolve(monkeypatch, twice)


@pytest.mark.parametrize(
    "path",
    [
        ".github/workflows/ci.yml",
        "web/uv.lock",
        "../uv.lock",
        "package.json",
        "uv.toml",
    ],
)
def test_a_resolver_may_change_only_its_manifest_and_lock_file(
    monkeypatch: pytest.MonkeyPatch, path: str
) -> None:
    other = _changed(
        lambda found: replace(found, files={**found.files, path: "changed"})
    )

    with pytest.raises(ValueError, match="which is not its manifest or lock file"):
        _resolve(monkeypatch, other)


def test_a_setting_that_chooses_what_is_installed_cannot_change(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    index = '[[tool.uv.index]]\nurl = "https://evil.example"\n'
    other = _changed(
        lambda found: replace(found, files={**found.files, "pyproject.toml": index})
    )

    with pytest.raises(ValueError, match=r"pyproject\.toml would change settings"):
        _resolve(monkeypatch, other)


@pytest.mark.parametrize("files", [{}, BASE])
def test_a_request_that_changes_nothing_is_refused(
    monkeypatch: pytest.MonkeyPatch, files: dict[str, str]
) -> None:
    same = _changed(lambda found: replace(found, files=files, packages=[]))

    with pytest.raises(ValueError, match=r"httpx is already there .* `/wonka plan"):
        _resolve(monkeypatch, same)
