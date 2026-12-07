"""Print what the store holds of an issue or a repository, for people and `jq`."""

from __future__ import annotations

import argparse
import json
from typing import get_args

from wonka.git import IssueReference, RepositoryReference
from wonka.lessons import Lessons
from wonka.settings import github_host, workspace_store
from wonka.workspace.log import LessonKind


def print_log(args: argparse.Namespace) -> int:
    """Print an issue's log as JSON."""
    reference = IssueReference.parse(args.issue, github_host())
    log = workspace_store().log(reference)
    if log is None:
        raise ValueError(f"{reference.url} has no log: Wonka never took it.")
    print(json.dumps(log, indent=2))
    return 0


def print_lessons(args: argparse.Namespace) -> int:
    """Print a repository's lessons, under the kind of agent that follows them."""
    slug = RepositoryReference.from_slug(args.repository).slug
    lessons = Lessons(workspace_store(), slug)
    sections = [
        f"{kind.capitalize()} lessons:\n" + "\n".join(texts)
        for kind in get_args(LessonKind)
        if (texts := lessons.read(kind))
    ]
    print("\n\n".join(sections) if sections else f"{slug} has no lessons yet.")
    return 0
