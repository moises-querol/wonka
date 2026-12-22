"""Print what the store holds of an issue or a repository, for people and `jq`."""

from __future__ import annotations

import json
from typing import get_args

from wonka.git import IssueReference, RepositoryReference
from wonka.lessons import Lessons
from wonka.settings import github_host, workspace_store
from wonka.workspace.log import LessonKind


def print_log(issue: str) -> int:
    """Print the log of the issue at the URL `issue` as JSON."""
    reference = IssueReference.parse(issue, github_host())
    log = workspace_store().log(reference)
    if log is None:
        raise ValueError(f"{reference.url} has no log: Wonka never took it.")
    print(json.dumps(log, indent=2))
    return 0


def print_lessons(repository: str) -> int:
    """Print the lessons of `<owner>/<repository>`, under the kind of agent
    that follows them."""
    slug = RepositoryReference.from_slug(repository).slug
    lessons = Lessons(workspace_store(), slug)
    sections = [
        f"{kind.capitalize()} lessons:\n" + "\n".join(texts)
        for kind in get_args(LessonKind)
        if (texts := lessons.read(kind))
    ]
    print("\n\n".join(sections) if sections else f"{slug} has no lessons yet.")
    return 0
