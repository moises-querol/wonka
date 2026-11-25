"""Commit statuses: reading those of a commit, and setting Wonka's own."""

from __future__ import annotations

from typing import Literal

from wonka.git import payloads as parse
from wonka.git.payloads import JsonObject
from wonka.git.records import Check

# The status Wonka sets on its pull requests' heads while `read_check` is on,
# which branch protection can require. It says nothing about the code.
READ_CHECK_CONTEXT = "wonka/read-check"
StatusState = Literal["pending", "success"]


class CommitStatuses:
    """The commit status requests of `GitHub`, which supplies `_api`."""

    def _api(self, slug: str, *arguments: str, fields: JsonObject | None = None) -> str:
        raise NotImplementedError

    def commit_statuses(self, slug: str, commit: str) -> tuple[Check, ...]:
        """Read the latest status of each context on a commit."""
        return parse.commit_statuses(
            parse.pages(
                self._api(
                    slug,
                    "--paginate",
                    f"repos/{slug}/commits/{commit}/statuses?per_page=100",
                )
            )
        )

    def set_commit_status(
        self,
        slug: str,
        commit: str,
        state: StatusState,
        description: str,
        context: str = READ_CHECK_CONTEXT,
    ) -> None:
        """Set a commit's status for a context, replacing the one it had."""
        self._api(
            slug,
            f"repos/{slug}/statuses/{commit}",
            fields={"state": state, "description": description, "context": context},
        )
