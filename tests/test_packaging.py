from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml

WORKFLOWS = Path(__file__).parents[1] / ".github" / "workflows"


def _workflow(name: str) -> dict[Any, Any]:
    return yaml.safe_load((WORKFLOWS / name).read_text(encoding="utf-8"))


def test_releases_build_once_and_publish_to_testpypi_then_pypi() -> None:
    workflow = _workflow("publish.yml")
    jobs = workflow["jobs"]

    # YAML reads the key `on` as True.
    assert workflow[True] == {"push": {"tags": ["v*"]}}
    assert list(jobs) == ["build", "publish-to-testpypi", "publish-to-pypi"]
    assert jobs["publish-to-testpypi"]["needs"] == "build"
    assert jobs["publish-to-pypi"]["needs"] == "publish-to-testpypi"
    assert jobs["publish-to-testpypi"]["environment"] == {
        "name": "testpypi",
        "url": "https://test.pypi.org/p/wonka-factory",
    }
    assert jobs["publish-to-pypi"]["environment"] == {
        "name": "pypi",
        "url": "https://pypi.org/p/wonka-factory",
    }
    for name in ("publish-to-testpypi", "publish-to-pypi"):
        uses = [step["uses"] for step in jobs[name]["steps"]]
        assert uses[0].startswith("actions/download-artifact@")
        assert uses[1] == "pypa/gh-action-pypi-publish@release/v1"
        assert not any("run" in step for step in jobs[name]["steps"])
    upload = jobs["publish-to-testpypi"]["steps"][1]
    assert upload["with"] == {"repository-url": "https://test.pypi.org/legacy/"}


def test_only_the_publish_jobs_may_mint_an_upload_token() -> None:
    workflow = _workflow("publish.yml")
    jobs = workflow["jobs"]
    text = (WORKFLOWS / "publish.yml").read_text(encoding="utf-8")

    assert workflow["permissions"] == {"contents": "read"}
    assert "permissions" not in jobs["build"]
    for name in ("publish-to-testpypi", "publish-to-pypi"):
        assert jobs[name]["permissions"] == {"id-token": "write"}
    assert "secrets." not in text
    checkouts = [
        step
        for job in jobs.values()
        for step in job["steps"]
        if str(step.get("uses", "")).startswith("actions/checkout@")
    ]
    assert checkouts
    assert all(step["with"]["persist-credentials"] is False for step in checkouts)


def test_ci_builds_the_distributions_and_runs_the_wheel_alone() -> None:
    runs = "\n".join(
        str(step.get("run", ""))
        for step in _workflow("ci.yml")["jobs"]["package"]["steps"]
    )

    assert "uv build --no-sources" in runs
    assert "twine check --strict dist/*" in runs
    assert 'uv run --isolated --no-project --with "$wheel" wonka --version' in runs
    assert 'uv run --isolated --no-project --with "$wheel" wonka --help' in runs
