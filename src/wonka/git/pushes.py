"""Who pushed to a branch, and the role they hold in its repository."""

from __future__ import annotations

import json
import urllib.parse

from wonka.git import payloads as parse
from wonka.git.payloads import JsonObject
from wonka.git.process import NotFoundError
from wonka.git.records import ASSOCIATIONS, Pusher

OWNER, MEMBER, COLLABORATOR = ASSOCIATIONS
# The role GitHub names for an account that holds none in the repository.
NO_ROLE = "NONE"
# The latest pushes are listed first, so the head's is on the first page.
_ACTIVITY_PAGE = 100
_COLLABORATORS_PAGE = 100
_BOT = "Bot"
_ORGANIZATION = "Organization"


class Pushes:
    """The push requests of `GitHub`, which supplies `_api`."""

    def _api(self, slug: str, *arguments: str, fields: JsonObject | None = None) -> str:
        raise NotImplementedError

    def pusher(self, slug: str, branch: str, commit: str) -> Pusher | None:
        """Who pushed `commit` as the head of `branch`.

        GitHub's activity of the repository records each push, force pushes
        included, with the account that made it. Returns None when it records
        no push that left the branch at `commit`, or none with an account.
        """
        activities = parse.pages(
            self._api(
                slug,
                "--method",
                "GET",
                f"repos/{slug}/activity",
                "--raw-field",
                f"ref=refs/heads/{branch}",
                "--raw-field",
                f"per_page={_ACTIVITY_PAGE}",
            )
        )
        for activity in activities:
            if activity.get("after") != commit:
                continue
            actor = activity.get("actor") or {}
            login = actor.get("login")
            if isinstance(login, str) and login:
                return Pusher(login, actor.get("type") == _BOT)
        return None

    def association(self, slug: str, login: str) -> str:
        """The role an account holds in a repository, as GitHub's
        `author_association` of a comment names it.

        The owner is `OWNER`. Of the accounts with access, those an
        organization's repository lists as outside collaborators are
        `COLLABORATOR`, and the rest are its `MEMBER`s; every account with
        access to a user's repository is a `COLLABORATOR`. Any other is
        `NONE`.
        """
        owner = slug.split("/", 1)[0]
        if login.lower() == owner.lower():
            return OWNER
        quoted = urllib.parse.quote(login, safe="")
        try:
            self._api(slug, "--method", "GET", f"repos/{slug}/collaborators/{quoted}")
        except NotFoundError:
            return NO_ROLE
        repository = json.loads(self._api(slug, "--method", "GET", f"repos/{slug}"))
        if (repository.get("owner") or {}).get("type") != _ORGANIZATION:
            return COLLABORATOR
        outside = parse.pages(
            self._api(
                slug,
                "--paginate",
                "--method",
                "GET",
                f"repos/{slug}/collaborators?affiliation=outside"
                f"&per_page={_COLLABORATORS_PAGE}",
            )
        )
        logins = {str(entry.get("login") or "").lower() for entry in outside}
        return COLLABORATOR if login.lower() in logins else MEMBER
