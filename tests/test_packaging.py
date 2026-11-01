from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml

WORKFLOWS = Path(__file__).parents[1] / ".github" / "workflows"
DOCKERFILES = Path(__file__).parents[1] / "dockerfiles"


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


def test_the_images_publish_only_after_pypi_and_alone_may_write_packages() -> None:
    jobs = _workflow("publish.yml")["jobs"]
    text = (WORKFLOWS / "publish.yml").read_text(encoding="utf-8")

    assert jobs["publish-images"]["needs"] == "publish-to-pypi"
    assert jobs["publish-images"]["permissions"] == {
        "contents": "read",
        "packages": "write",
    }
    for name, job in jobs.items():
        if name != "publish-images":
            assert "packages" not in job.get("permissions", {})
    for image in ("wonka", "wonka-python"):
        assert f'ghcr.io/moises-querol/{image}:$version"' in text
        assert f"ghcr.io/moises-querol/{image}:latest" in text


def test_ci_builds_both_images_and_runs_wonka_without_pushing() -> None:
    steps = _workflow("ci.yml")["jobs"]["images"]["steps"]
    commands = "\n".join(str(step.get("run", "")) for step in steps)

    assert "dockerfiles/wonka.Dockerfile" in commands
    assert "dockerfiles/python.Dockerfile" in commands
    assert "docker run --rm wonka --version" in commands
    assert "docker push" not in commands
    assert "docker login" not in commands


def _text(dockerfile: str) -> str:
    return (DOCKERFILES / dockerfile).read_text(encoding="utf-8")


def _directive_values(dockerfile: str, directive: str) -> list[str]:
    """Return what each line of a Dockerfile starting with `directive` names."""
    return [
        line.split(maxsplit=1)[1].strip()
        for line in _text(dockerfile).splitlines()
        if line.startswith(f"{directive} ")
    ]


def test_both_images_run_as_a_non_root_user() -> None:
    for dockerfile in ("wonka.Dockerfile", "python.Dockerfile"):
        assert _directive_values(dockerfile, "USER") == ["wonka"]
        assert "RUN useradd --create-home wonka" in _text(dockerfile)


def test_the_python_image_keeps_what_the_sandbox_code_needs() -> None:
    text = _text("python.Dockerfile")
    apt_installs = [line for line in text.splitlines() if "apt-get install" in line]

    for tool in ("git", "make", "nodejs"):
        assert any(tool in line.split() for line in apt_installs)
    assert "pip install --no-cache-dir uv==" in text
    assert "uv tool install zensical==" in text
    assert "FROM python:" in text
    assert "COPY dist/" not in text
    assert "uv pip install" not in text


def test_the_wonka_image_installs_the_tools_wonka_calls() -> None:
    text = _text("wonka.Dockerfile")
    apt_installs = [line for line in text.splitlines() if "apt-get install" in line]

    for tool in ("git", "gh", "podman"):
        assert any(tool in line.split() for line in apt_installs)
    assert "pip install --no-cache-dir uv==" in text


def test_the_wonka_image_installs_the_release_wheel_and_runs_it() -> None:
    text = _text("wonka.Dockerfile")

    assert "COPY dist/ /tmp/dist/" in text
    assert "uv pip install --system /tmp/dist/*.whl" in text
    assert _directive_values("wonka.Dockerfile", "ENTRYPOINT") == ['["wonka"]']
