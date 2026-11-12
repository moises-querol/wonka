"""What `wonka.sandbox` asks podman about the containers left behind."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest
from helpers import FakePodman, container, printed

from wonka.sandbox import (
    ListedContainer,
    SandboxError,
    list_containers,
    podman,
    remove_leftover_containers,
    runs_image,
)
from wonka.sandbox.podman import labelled_containers
from wonka.workspace.issue import IssueWorkspace

LISTING = ["podman", "ps", "-a", "--format", "json"]


def test_labelled_containers_lists_the_id_and_issue_of_each_container(
    fake_podman: FakePodman,
) -> None:
    fake_podman.containers = [
        container("abc", "acme/widgets/42"),
        {"Id": "def", "Labels": {}},
        {"Id": "ghi"},
        {"Id": "jkl", "Labels": {"other": "label"}},
        container("mno", "acme/widgets/43"),
    ]

    assert labelled_containers() == [
        ("abc", "acme/widgets/42"),
        ("mno", "acme/widgets/43"),
    ]
    assert fake_podman.listings == [LISTING]


def test_a_failed_listing_names_no_container(fake_podman: FakePodman) -> None:
    fake_podman.listing_fails = True
    fake_podman.containers = [container("abc", "acme/widgets/42")]

    assert labelled_containers() == []


def test_a_garbled_listing_names_no_container(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        podman.subprocess,
        "run",
        lambda arguments, **kwargs: subprocess.CompletedProcess(
            arguments, 0, "not a listing", ""
        ),
    )

    assert labelled_containers() == []


def test_a_missing_podman_names_no_container(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def missing(arguments: list[str], **kwargs: object) -> None:
        raise FileNotFoundError(arguments[0])

    monkeypatch.setattr(podman.subprocess, "run", missing)

    assert labelled_containers() == []


def _issue_folder(tmp_path: Path, *parts: str) -> Path:
    """The workspace folder of one issue, under the test's own workspace."""
    folder = tmp_path.joinpath("workspace", *parts)
    folder.mkdir(parents=True)
    return folder


def test_remove_leftover_containers_removes_the_ones_no_process_holds(
    fake_podman: FakePodman, capsys: pytest.CaptureFixture[str]
) -> None:
    fake_podman.containers = [
        container("abc", "acme/widgets/42"),
        container("def", "acme/widgets/43"),
    ]

    assert remove_leftover_containers() == 2

    assert fake_podman.removed == ["abc", "def"]
    assert printed(capsys.readouterr().out) == [
        "Removed leftover container abc of issue acme/widgets/42",
        "Removed leftover container def of issue acme/widgets/43",
    ]


def test_a_container_whose_issue_is_in_use_stays(
    tmp_path: Path, fake_podman: FakePodman, capsys: pytest.CaptureFixture[str]
) -> None:
    busy = _issue_folder(tmp_path, "acme", "widgets", "42")
    fake_podman.containers = [
        container("abc", "acme/widgets/42"),
        container("def", "acme/widgets/43"),
    ]

    with IssueWorkspace(busy).lock():
        assert remove_leftover_containers() == 1

    assert fake_podman.removed == ["def"]
    assert printed(capsys.readouterr().out) == [
        "Removed leftover container def of issue acme/widgets/43"
    ]


def test_a_container_whose_lock_names_a_dead_process_is_removed(
    tmp_path: Path,
    fake_podman: FakePodman,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    abandoned = _issue_folder(tmp_path, "acme", "widgets", "42")
    (abandoned / "run.lock").write_text("12345", encoding="utf-8")

    def no_such_process(process: int, signal: int) -> None:
        raise ProcessLookupError

    monkeypatch.setattr(os, "kill", no_such_process)
    fake_podman.containers = [container("abc", "acme/widgets/42")]

    assert remove_leftover_containers() == 1

    assert fake_podman.removed == ["abc"]


def test_list_containers_raises_when_the_listing_fails(
    fake_podman: FakePodman,
) -> None:
    fake_podman.listing_fails = True

    with pytest.raises(SandboxError, match="podman ps failed"):
        list_containers()


@pytest.mark.parametrize(
    ("listed", "configured", "expected"),
    [
        ("localhost/wonka-python:latest", "wonka-python", True),
        ("docker.io/library/python:3.12-slim", "python:3.12-slim", True),
        ("ghcr.io/acme/wonka-python:3.12", "ghcr.io/acme/wonka-python:3.12", True),
        ("localhost:5000/wonka-python", "localhost:5000/wonka-python:latest", True),
        ("localhost/wonka-python:3.12", "wonka-python", False),
        ("localhost/not-wonka-python:latest", "wonka-python", False),
    ],
)
def test_runs_image_ignores_the_registry_but_not_the_name_or_tag(
    listed: str, configured: str, expected: bool
) -> None:
    found = ListedContainer("abc", listed, "exited", None)

    assert runs_image(found, configured) is expected
