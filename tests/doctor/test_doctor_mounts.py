"""`wonka doctor` in a container: the workspace and the database must be on
mounts from the host, or the container takes them with it."""

from __future__ import annotations

from pathlib import Path, PurePosixPath

import pytest
from helpers import check_lines

from wonka import cli
from wonka.doctor import command as doctor
from wonka.doctor import mounts

ROOT = "1 0 0:1 / / rw - overlay overlay rw"


@pytest.fixture
def in_a_container(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    marker = tmp_path / ".containerenv"
    marker.touch()
    monkeypatch.setattr(doctor, "CONTAINER_MARKERS", (marker,))


def _mount_only(tmp_path: Path, *lines: str) -> None:
    """Have the container list its root, and `lines`, as its only mounts."""
    (tmp_path / "mountinfo").write_text(
        "\n".join([ROOT, *lines]) + "\n", encoding="utf-8"
    )


def _doctor(capsys: pytest.CaptureFixture[str]) -> list[str]:
    cli.main(["doctor"])
    return check_lines(capsys.readouterr().out, doctor.HOST_MOUNTS)


@pytest.mark.usefixtures("in_a_container", "fake_podman")
def test_a_workspace_and_database_on_host_mounts_pass(
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert _doctor(capsys) == [
        f"[PASS] {doctor.HOST_MOUNTS}: the workspace and the database are on "
        "mounts from the host"
    ]


@pytest.mark.usefixtures("in_a_container", "fake_podman")
def test_a_workspace_in_the_container_fails_and_names_both_paths(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _mount_only(tmp_path, f"2 1 8:1 / {tmp_path.resolve() / 'home'} rw - ext4 sda rw")
    workspace = (tmp_path / "workspace").resolve()

    (line,) = _doctor(capsys)

    assert line == (
        f"[FAIL] {doctor.HOST_MOUNTS}: [paths] workspace {workspace} and "
        f"[paths] database {workspace / 'wonka.db'} are not on a mount from the "
        "host, so removing the container deletes what Wonka keeps there. Mount "
        "each path from the host at the same path, with `-v <path>:<path>`."
    )


@pytest.mark.usefixtures("in_a_container", "fake_podman")
def test_a_database_on_a_memory_mount_fails_and_names_only_it(
    tmp_path: Path, config_file: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    database = tmp_path.resolve() / "scratch" / "wonka.db"
    with config_file.open("a", encoding="utf-8") as config:
        config.write(f'database = "{database}"\n')
    _mount_only(
        tmp_path,
        f"2 1 8:1 / {tmp_path.resolve()} rw - ext4 sda rw",
        f"3 2 0:9 / {database.parent} rw - tmpfs tmpfs rw",
    )

    (line,) = _doctor(capsys)

    assert line.startswith(
        f"[FAIL] {doctor.HOST_MOUNTS}: [paths] database {database} is not on"
    )


@pytest.mark.usefixtures("fake_podman")
def test_outside_a_container_the_mounts_go_unchecked(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _mount_only(tmp_path)

    assert _doctor(capsys) == []


def test_the_deepest_mount_holds_a_path_and_escapes_are_read() -> None:
    listed = mounts.mounts(
        f"{ROOT}\n"
        "2 1 8:1 / /srv rw - xfs sdb rw\n"
        "3 2 8:2 / /srv/my\\040data rw - ext4 sdc rw\n"
    )

    held = mounts.covering(Path("/srv/my data/wonka.db"), listed)
    root = mounts.covering(Path("/srvx/wonka.db"), listed)

    assert held == mounts.Mount(PurePosixPath("/srv/my data"), "ext4")
    assert held is not None
    assert held.from_host
    assert root == mounts.Mount(PurePosixPath("/"), "overlay")
    assert root is not None
    assert not root.from_host
