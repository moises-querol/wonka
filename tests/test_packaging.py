from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml

WORKFLOWS = Path(__file__).parents[1] / ".github" / "workflows"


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
