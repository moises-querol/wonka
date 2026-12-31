"""Records read from the JSON the host's REST and GraphQL APIs answer with."""

from __future__ import annotations

import json
from typing import Any

from wonka.git.host import Host
from wonka.git.records import (
    Check,
    Comment,
    IssueReference,
    LabelledIssue,
    PullRequest,
    PullRequestFile,
    ReviewThread,
)

# A JSON object from GitHub's API, read field by field where it is parsed.
JsonObject = dict[str, Any]

FINAL_STATUS_STATES = frozenset({"success", "failure", "error"})
_STATUS_CONCLUSIONS = {
    "success": "success",
    "failure": "failure",
    "error": "failure",
}
_ACTIONS_APP = "github-actions"


def comment(payload: JsonObject, kind: str) -> Comment:
    user = payload.get("user") or {}
    return Comment(
        id=int(payload["id"]),
        kind=kind,
        author=str(user.get("login", "ghost")),
        association=str(payload.get("author_association", "NONE")),
        body=str(payload.get("body") or ""),
        updated_at=str(payload.get("updated_at") or payload.get("submitted_at") or ""),
        created_at=str(payload.get("created_at") or ""),
        path=payload.get("path"),
        line=payload.get("line"),
        bot=user.get("type") == "Bot",
        in_reply_to=payload.get("in_reply_to_id"),
        state=str(payload.get("state") or ""),
    )


def labelled_issue(payload: JsonObject, host: Host) -> LabelledIssue:
    summary = payload.get("issue_dependencies_summary") or {}
    return LabelledIssue(
        IssueReference.parse(str(payload["html_url"]), host),
        int(summary.get("total_blocked_by", 0)),
        *(str(payload.get(key) or "") for key in ("created_at", "title", "body")),
        open=payload.get("state", "open") == "open",
        comments=int(payload.get("comments") or 0),
        labels=tuple(
            str(label["name"] if isinstance(label, dict) else label)
            for label in payload.get("labels") or []
        ),
    )


def pull_request(payload: JsonObject) -> PullRequest:
    mergeable = payload.get("mergeable")
    return PullRequest(
        number=int(payload["number"]),
        url=str(payload["html_url"]),
        head_commit=str((payload.get("head") or {}).get("sha") or ""),
        draft=bool(payload.get("draft")),
        external_id=str(payload.get("node_id") or ""),
        title=str(payload.get("title") or ""),
        branch=str((payload.get("head") or {}).get("ref") or ""),
        mergeable=mergeable if isinstance(mergeable, bool) else None,
    )


def check(payload: JsonObject) -> Check:
    output = payload.get("output") or {}
    summary = [output.get("title"), output.get("summary")]
    app = payload.get("app") or {}
    return Check(
        id=int(payload["id"]),
        name=str(payload["name"]),
        status=str(payload.get("status") or ""),
        conclusion=payload.get("conclusion"),
        summary="\n".join(str(piece) for piece in summary if piece),
        has_log=app.get("slug") == _ACTIONS_APP,
        details_url=str(payload.get("html_url") or ""),
        integration_id=app_id(app.get("id")),
    )


def app_id(value: object) -> int | None:
    """Read an integration's id; the host gives none, or a negative one, for any."""
    return value if isinstance(value, int) and value > 0 else None


def _commit_status(payload: JsonObject) -> Check:
    state = str(payload.get("state") or "")
    return Check(
        id=int(payload["id"]),
        name=str(payload.get("context") or ""),
        status="completed" if state in FINAL_STATUS_STATES else "in_progress",
        conclusion=_STATUS_CONCLUSIONS.get(state),
        summary=str(payload.get("description") or ""),
        details_url=str(payload.get("target_url") or ""),
        integration_status=(payload.get("creator") or {}).get("type") == "Bot",
    )


def commit_statuses(payloads: list[JsonObject]) -> tuple[Check, ...]:
    """Keep the latest commit status of each context, the newest first."""
    latest: dict[str, Check] = {}
    for payload in payloads:
        check = _commit_status(payload)
        if check.name and check.name not in latest:
            latest[check.name] = check
    return tuple(latest.values())


def pull_request_file(payload: JsonObject) -> PullRequestFile:
    return PullRequestFile(
        path=str(payload["filename"]),
        status=str(payload.get("status") or ""),
        additions=int(payload.get("additions") or 0),
        deletions=int(payload.get("deletions") or 0),
    )


def documents(text: str) -> list[Any]:
    """Read the JSON documents `gh api --paginate` prints one after another."""
    decoder = json.JSONDecoder()
    documents: list[Any] = []
    position = 0
    while position < len(text):
        if text[position].isspace():
            position += 1
            continue
        document, position = decoder.raw_decode(text, position)
        documents.append(document)
    return documents


def pages(text: str, key: str | None = None) -> list[JsonObject]:
    """Join the JSON arrays `gh api --paginate` prints one after another.

    With a `key`, every page is an object that holds its array under it.
    """
    return [item for page in documents(text) for item in (page[key] if key else page)]


def review_thread(payload: JsonObject) -> ReviewThread:
    comments = (payload.get("comments") or {}).get("nodes") or []
    first = (comments[0].get("author") or {}) if comments else {}
    return ReviewThread(
        id=str(payload["id"]),
        resolved=bool(payload.get("isResolved")),
        bot=first.get("__typename") == "Bot",
        comments=frozenset(
            int(comment["databaseId"])
            for comment in comments
            if comment.get("databaseId") is not None
        ),
    )
