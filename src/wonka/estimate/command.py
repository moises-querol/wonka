"""`wonka estimate`: a milestone's tokens and timeline from the project's history.

It works in three phases: it brings the repository's history up to date in
the store, sizes every open issue in scope, and estimates each issue from
the closest history, scheduling them over their "blocked by" links.
"""

from __future__ import annotations

import argparse
from datetime import UTC, datetime

from wonka.config import ROLES
from wonka.estimate import history, output, sizing
from wonka.estimate.figures import History
from wonka.estimate.forecast import forecast
from wonka.git import GitHub, LabelledIssue, RepositoryReference
from wonka.model_errors import explained
from wonka.models import ModelFactory
from wonka.settings import (
    github_account,
    github_host,
    label,
    model_settings,
    serve_workers,
    workspace_store,
)


def _in_milestone(
    github: GitHub, slug: str, issues: tuple[LabelledIssue, ...], milestone: str
) -> list[LabelledIssue]:
    """The issues of one milestone; raises `ValueError` naming one it lacks."""
    titles = github.milestones(slug)
    if milestone not in titles:
        known = ", ".join(repr(title) for title in titles) or "none"
        raise ValueError(
            f"{slug} has no milestone {milestone!r}. Its milestones: {known}."
        )
    return [issue for issue in issues if issue.milestone == milestone]


@explained
def run(args: argparse.Namespace) -> int:
    """Print the estimate of the open issues labelled for Wonka in a repository.

    `--milestone` keeps one milestone's issues, and `--workers` sets how many
    issues Wonka works on at once, `[serve] workers` by default.
    """
    slug = RepositoryReference.from_slug(args.repository, github_host()).slug
    github = GitHub(github_account())
    store = workspace_store()
    history.gather(github, store, slug)
    issues = list(github.labelled_issues(slug, label()))
    scope = f"open issues labelled `{label()}`"
    if args.milestone is not None:
        issues = _in_milestone(github, slug, tuple(issues), args.milestone)
        scope += f" in milestone {args.milestone!r}"
    if not issues:
        print(f"{slug} has no {scope}.")
        return 0
    roles = model_settings(ROLES)
    size = sizing.sizer(lambda: ModelFactory.create(roles["plan"]))
    work, spent = sizing.size_issues(
        issues, store, sizing.Toolchains(github, slug), size
    )
    if not work:
        print(f"{slug} has no work left in its {scope}.")
        return 0
    work = sizing.with_blockers(work, github)
    implementing = roles["implement"].label
    models = [implementing, *sorted({s.label for s in roles.values()} - {implementing})]
    workers = args.workers or serve_workers()
    owner = slug.split("/", 1)[0]
    result = forecast(work, History(slug, store.history(owner)), models, workers)
    title = f"Estimate of the {scope} of {slug}, {workers} at once"
    print(output.render(title, result, datetime.now(UTC), spent))
    return 0
