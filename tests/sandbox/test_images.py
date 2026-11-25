"""Pulling the configured and shipped images again, as `wonka clean` does."""

from __future__ import annotations

import pytest
from helpers import FakePodman

from wonka.sandbox import refresh
from wonka.sandbox.images import repository


@pytest.mark.parametrize(
    ("image", "name"),
    [
        ("docker.io/library/golang:{version}", "docker.io/library/golang"),
        ("ghcr.io/astral-sh/uv:debian", "ghcr.io/astral-sh/uv"),
        ("localhost:5000/tools", "localhost:5000/tools"),
        ("registry.example.com/node@sha256:abc", "registry.example.com/node"),
    ],
)
def test_an_images_repository_drops_its_tag_and_digest(image: str, name: str) -> None:
    assert repository(image) == name


def test_every_local_tag_of_a_wanted_repository_is_pulled(
    fake_podman: FakePodman,
) -> None:
    fake_podman.images = [
        "docker.io/library/golang:1.24",
        "docker.io/library/golang:1.25",
        "docker.io/library/node:22",
        "docker.io/library/postgres:17",
    ]

    pulled = refresh(["docker.io/library/golang:{version}", "node:{version}"])

    assert pulled == 3
    assert fake_podman.pulled == [
        "docker.io/library/golang:1.24",
        "docker.io/library/golang:1.25",
        "docker.io/library/node:22",
    ]


def test_a_failed_pull_is_printed_and_the_others_still_run(
    fake_podman: FakePodman, capsys: pytest.CaptureFixture[str]
) -> None:
    fake_podman.images = ["docker.io/library/golang:1.24", "docker.io/library/golang:1"]
    fake_podman.pull_fails = {"docker.io/library/golang:1"}

    assert refresh(["docker.io/library/golang:{version}"]) == 1

    assert fake_podman.pulled == [
        "docker.io/library/golang:1",
        "docker.io/library/golang:1.24",
    ]
    error = capsys.readouterr().err
    assert "could not pull docker.io/library/golang:1: manifest unknown" in error


def test_a_failed_listing_pulls_nothing(
    fake_podman: FakePodman,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    def missing(arguments: list[str], **kwargs: object) -> object:
        raise FileNotFoundError(arguments[0])

    monkeypatch.setattr("wonka.sandbox.podman.subprocess.run", missing)

    assert refresh(["docker.io/library/golang:{version}"]) == 0
    assert "Could not list the local images to pull" in capsys.readouterr().err
