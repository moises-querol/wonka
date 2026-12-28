from __future__ import annotations

import json
import tomllib
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).parents[1]
WORKFLOWS = ROOT / ".github" / "workflows"


def _workflow(name: str) -> dict[Any, Any]:
    return yaml.safe_load((WORKFLOWS / name).read_text(encoding="utf-8"))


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


def test_the_image_is_published_after_pypi_from_its_wheel() -> None:
    jobs = _workflow("publish.yml")["jobs"]
    job = jobs["publish-images"]
    names = [step.get("name", step.get("uses")) for step in job["steps"]]
    commands = [str(step.get("run", "")) for step in job["steps"]]

    assert list(jobs) == [
        "build",
        "publish-to-testpypi",
        "publish-to-pypi",
        "publish-images",
    ]
    assert job["needs"] == "publish-to-pypi"
    assert "actions/download-artifact@v8" in names
    assert any(
        "dockerfiles/wonka.Dockerfile" in run and "dist/" in run for run in commands
    )
    check = names.index("Check that the image runs the tag's version")
    login = next(i for i, run in enumerate(commands) if "docker login" in run)
    push = next(i for i, run in enumerate(commands) if "docker push" in run)
    assert check < login < push
    assert '"$IMAGE:${TAG#v}"' in commands[push]
    assert '"$IMAGE:latest"' in commands[push]
    assert job["env"]["IMAGE"] == "ghcr.io/moises-querol/wonka"


def test_only_publish_images_may_write_packages() -> None:
    for workflow in ("publish.yml", "ci.yml"):
        document = _workflow(workflow)
        assert "packages" not in document["permissions"]
        for name, job in document["jobs"].items():
            permissions = job.get("permissions", {})
            if name == "publish-images":
                assert permissions == {"contents": "read", "packages": "write"}
            else:
                assert "packages" not in permissions


def test_ci_builds_the_image_and_runs_each_tool_without_pushing() -> None:
    text = (WORKFLOWS / "ci.yml").read_text(encoding="utf-8")
    steps = _workflow("ci.yml")["jobs"]["image"]["steps"]
    commands = "\n".join(str(step.get("run", "")) for step in steps)

    assert "docker build -f dockerfiles/wonka.Dockerfile -t wonka dist/" in commands
    assert "docker run --rm wonka --version" in commands
    for tool in ("git", "gh", "uv", "podman"):
        assert f"docker run --rm --entrypoint {tool} wonka --version" in commands
    for command in ("docker login", "docker push", "podman login", "podman push"):
        assert command not in text
    for credential in ("packages:", "secrets.", "github.token"):
        assert credential not in text


def test_ci_opens_a_store_with_the_wheel_and_in_the_image() -> None:
    jobs = _workflow("ci.yml")["jobs"]
    for job in ("package", "image"):
        commands = "\n".join(str(step.get("run", "")) for step in jobs[job]["steps"])
        assert "scripts/check_installed_store.py" in commands, job


def test_release_please_starts_from_the_packaged_version() -> None:
    manifest = json.loads((ROOT / ".release-please-manifest.json").read_text("utf-8"))
    project = tomllib.loads((ROOT / "pyproject.toml").read_text("utf-8"))["project"]
    lock = tomllib.loads((ROOT / "uv.lock").read_text("utf-8"))
    locked = [p["version"] for p in lock["package"] if p["name"] == project["name"]]

    assert manifest == {".": project["version"]}
    assert locked == [project["version"]]


def test_release_please_updates_the_lock_and_tags_the_bare_version() -> None:
    config = json.loads((ROOT / "release-please-config.json").read_text("utf-8"))
    package = config["packages"]["."]

    assert package["release-type"] == "python"
    assert package["bump-minor-pre-major"] is True
    assert package["include-component-in-tag"] is False
    # release-please wraps each TOML string in an object, so its selector needs
    # `.name.value`; with `.name` it matches nothing and only logs a warning.
    assert package["extra-files"] == [
        {
            "type": "toml",
            "path": "uv.lock",
            "jsonpath": "$.package[?(@.name.value=='wonka-factory')].version",
        }
    ]


def test_the_release_workflow_writes_only_with_its_own_token() -> None:
    workflow = _workflow("release.yml")
    [step] = workflow["jobs"]["release-please"]["steps"]

    assert workflow["permissions"] == {}
    assert step["uses"].startswith("googleapis/release-please-action@")
    assert step["with"]["token"] == "${{ secrets.RELEASE_PLEASE_TOKEN }}"
