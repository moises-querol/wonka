"""The debugging script that opens an issue's clone in Wonka's container."""

from __future__ import annotations

import importlib.util
from pathlib import Path
from types import ModuleType

import pytest

from wonka.git import GITHUB_COM, IssueReference
from wonka.sandbox import ISSUE_LABEL


def _script() -> ModuleType:
    path = Path(__file__).parents[1] / "scripts" / "sandbox_shell.py"
    spec = importlib.util.spec_from_file_location("sandbox_shell", path)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


script = _script()


@pytest.mark.parametrize(
    "issue", ["acme/widgets/42", "https://github.com/acme/widgets/issues/42"]
)
def test_an_issue_is_named_by_its_url_or_its_short_form(issue: str) -> None:
    assert script.issue_reference(issue) == IssueReference(
        "acme", "widgets", 42, GITHUB_COM
    )


def test_a_test_container_has_no_network_and_no_issue_label(tmp_path: Path) -> None:
    built = script.container_command(tmp_path / "repo", "image", ["bash"])

    assert "--network=none" in built
    assert "--label" not in built
    assert not any(part.startswith(ISSUE_LABEL) for part in built)
    assert built[-2:] == ["image", "bash"]


def test_an_install_container_has_the_network_and_cache_of_an_install(
    tmp_path: Path,
) -> None:
    repository = tmp_path / "acme" / "widgets" / "42" / "repo"

    built = script.container_command(repository, "image", ["bash"], mode="install")

    cache = tmp_path / "acme" / "widgets" / ".uv-cache"
    assert "--network=none" not in built
    assert any(part.startswith("--network=pasta") for part in built)
    assert f"{cache}:{cache}:rw" in built
    assert f"UV_CACHE_DIR={cache}" in built


def test_a_network_replaces_the_one_of_the_mode(tmp_path: Path) -> None:
    built = script.container_command(
        tmp_path / "repo", "image", ["bash"], network="pasta:--no-map-gw"
    )

    assert "--network=pasta:--no-map-gw" in built
    assert "--network=none" not in built


def test_a_terminal_is_asked_for_right_after_run(tmp_path: Path) -> None:
    built = script.container_command(
        tmp_path / "repo", "image", ["bash"], terminal=True
    )

    assert built[:3] == ["podman", "run", "-it"]


@pytest.mark.parametrize(
    ("argument", "failure"),
    [
        ("acme/widgets/42", "has not cloned this issue"),
        ("not-an-issue", "not-an-issue"),
    ],
)
def test_an_issue_without_a_clone_stops_and_says_so(
    argument: str, failure: str, capsys: pytest.CaptureFixture[str]
) -> None:
    with pytest.raises(SystemExit) as stopped:
        script.main([argument])

    assert stopped.value.code == 2
    assert failure in capsys.readouterr().err
