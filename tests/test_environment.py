from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from wonka import environment
from wonka.environment import install_dependencies, subprocess_environment


def test_subprocess_environment_drops_credentials(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for name in ("GH_TOKEN", "GITHUB_TOKEN", "ANTHROPIC_API_KEY", "DB_PASSWORD"):
        monkeypatch.setenv(name, "secret")
    monkeypatch.setenv("VIRTUAL_ENV", "/wonka/.venv")
    monkeypatch.setenv("WONKA_MODEL", "test-model")

    result = subprocess_environment()

    assert not {"GH_TOKEN", "GITHUB_TOKEN", "ANTHROPIC_API_KEY", "OPENAI_API_KEY"} & {
        *result
    }
    assert "DB_PASSWORD" not in result
    assert "VIRTUAL_ENV" not in result
    assert result["WONKA_MODEL"] == "test-model"
    assert result["PATH"]
    assert result["PYTHONDONTWRITEBYTECODE"] == "1"


@pytest.fixture
def uv_calls(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, object]]:
    calls: list[dict[str, object]] = []

    def fake_run(arguments: list[str], **kwargs: object) -> object:
        calls.append({"arguments": arguments, **kwargs})
        return subprocess.CompletedProcess(arguments, 0, "", "")

    monkeypatch.setattr(environment.subprocess, "run", fake_run)
    return calls


def test_install_dependencies_syncs_a_locked_clone_without_credentials(
    tmp_path: Path, uv_calls: list[dict[str, object]], monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "uv.lock").write_text("", encoding="utf-8")
    monkeypatch.setenv("GH_TOKEN", "secret")

    assert install_dependencies(tmp_path, 60) is True

    (call,) = uv_calls
    assert call["arguments"] == ["uv", "sync"]
    assert call["cwd"] == tmp_path
    assert "GH_TOKEN" not in call["env"]


def test_install_dependencies_skips_clones_without_a_lock_file(
    tmp_path: Path, uv_calls: list[dict[str, object]]
) -> None:
    assert install_dependencies(tmp_path, 60) is False
    assert uv_calls == []


def test_install_dependencies_skips_an_existing_environment(
    tmp_path: Path, uv_calls: list[dict[str, object]]
) -> None:
    (tmp_path / "uv.lock").write_text("", encoding="utf-8")
    (tmp_path / ".venv").mkdir()

    assert install_dependencies(tmp_path, 60) is False
    assert uv_calls == []


def test_install_dependencies_reports_a_failed_sync(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "uv.lock").write_text("", encoding="utf-8")
    monkeypatch.setattr(
        environment.subprocess,
        "run",
        lambda arguments, **kwargs: subprocess.CompletedProcess(
            arguments, 1, "", "no solution found"
        ),
    )

    with pytest.raises(ValueError, match="uv sync failed: no solution found"):
        install_dependencies(tmp_path, 60)
