"""Reading and mounting paths below a root through no link."""

from __future__ import annotations

import os
import shutil
from pathlib import Path

import pytest

from wonka import confined


@pytest.fixture
def outside(tmp_path: Path) -> Path:
    """A folder outside the root, holding a dummy marker file."""
    folder = tmp_path / "host-only-fixture"
    folder.mkdir()
    (folder / "marker.txt").write_text("dummy host-only text\n", encoding="utf-8")
    return folder


@pytest.fixture
def root(tmp_path: Path) -> Path:
    folder = tmp_path / "root"
    (folder / "docs").mkdir(parents=True)
    (folder / "docs" / "guide.md").write_text("Inside.\n", encoding="utf-8")
    return folder


def test_an_ordinary_file_is_read(root: Path) -> None:
    assert confined.read_text(root, "docs/guide.md") == "Inside.\n"
    assert confined.read_text(root, Path("docs", "guide.md")) == "Inside.\n"


def test_a_missing_file_or_a_folder_reads_as_none(root: Path) -> None:
    assert confined.read_text(root, "docs/missing.md") is None
    assert confined.read_text(root, "missing/guide.md") is None
    assert confined.read_text(root, "docs") is None


def test_a_file_above_the_size_limit_reads_as_none(root: Path) -> None:
    size = len(b"Inside.\n")

    assert confined.read_bytes(root, "docs/guide.md", limit=size) == b"Inside.\n"
    assert confined.read_text(root, "docs/guide.md", limit=size) == "Inside.\n"
    assert confined.read_bytes(root, "docs/guide.md", limit=size - 1) is None
    assert confined.read_text(root, "docs/guide.md", limit=size - 1) is None


def test_a_link_at_any_component_reads_as_none(root: Path, outside: Path) -> None:
    (root / "marker.txt").symlink_to(outside / "marker.txt")
    (root / "linked").symlink_to(outside)
    (root / "inner").symlink_to(root / "docs")

    assert confined.read_text(root, "marker.txt") is None
    assert confined.read_text(root, "linked/marker.txt") is None
    assert confined.read_text(root, "inner/guide.md") is None


def test_a_fifo_reads_as_none_without_waiting_for_a_writer(root: Path) -> None:
    os.mkfifo(root / "pipe")

    assert confined.read_text(root, "pipe") is None


def test_a_path_that_climbs_out_is_refused(root: Path, outside: Path) -> None:
    with pytest.raises(confined.UnsafePathError):
        confined.read_text(root, "../host-only-fixture/marker.txt")
    with pytest.raises(confined.UnsafePathError):
        confined.check_folder(root, outside)


def test_folder_names_are_listed_only_through_real_folders(
    root: Path, outside: Path
) -> None:
    (root / "linked").symlink_to(outside)

    assert confined.folder_names(root, "docs") == ["guide.md"]
    assert confined.folder_names(root, "linked") == []
    assert confined.folder_names(root, "missing") == []


def test_a_folder_is_checked_down_to_a_missing_part(root: Path) -> None:
    confined.check_folder(root, root / "docs")
    confined.check_folder(root, root / "docs" / "missing" / "deeper")
    confined.check_folder(root, root)


@pytest.mark.parametrize("name", ["linked", "inner"])
def test_a_linked_folder_on_the_way_is_refused(
    root: Path, outside: Path, name: str
) -> None:
    (root / "linked").symlink_to(outside)
    (root / "inner").symlink_to(root / "docs")

    with pytest.raises(confined.UnsafePathError, match=name):
        confined.check_folder(root, root / name / "cache")


def test_a_file_on_the_way_is_refused(root: Path) -> None:
    with pytest.raises(confined.UnsafePathError, match=r"guide\.md"):
        confined.check_folder(root, root / "docs" / "guide.md")


def test_a_folder_swapped_for_a_link_midway_is_refused(
    root: Path, outside: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A link put in place after the walk has passed the folder above it."""
    (root / "docs" / "nested").mkdir()
    (root / "docs" / "nested" / "guide.md").write_text("Inside.\n")
    (outside / "guide.md").write_text("outside\n")
    real_open = os.open

    def swapping_open(path: object, flags: int, *args: object, **kwargs: object):
        descriptor = real_open(path, flags, *args, **kwargs)  # type: ignore[arg-type]
        if path == "docs":
            shutil.rmtree(root / "docs" / "nested")
            (root / "docs" / "nested").symlink_to(outside)
        return descriptor

    monkeypatch.setattr(confined.os, "open", swapping_open)

    assert confined.read_text(root, "docs/nested/guide.md") is None
