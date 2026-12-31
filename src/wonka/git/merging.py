"""Merging pull requests: directly, or through the base branch's merge queue."""

from __future__ import annotations

import json

from wonka.git.payloads import JsonObject
from wonka.git.records import MergeQueueState, PullRequest, QueueRemoval

# The reason GitHub gives when a person takes a pull request out of the queue.
MANUAL_REMOVAL = "manual"
_HAS_MERGE_QUEUE = """
query($owner: String!, $name: String!, $branch: String!) {
  repository(owner: $owner, name: $name) { mergeQueue(branch: $branch) { id } }
}
"""
_ENQUEUE = """
mutation($id: ID!, $head: GitObjectID!) {
  enqueuePullRequest(input: {pullRequestId: $id, expectedHeadOid: $head}) {
    mergeQueueEntry { id }
  }
}
"""
_QUEUE_STATE = """
query($owner: String!, $name: String!, $number: Int!) {
  repository(owner: $owner, name: $name) {
    pullRequest(number: $number) {
      isDraft
      mergeQueueEntry { state }
      timelineItems(
        last: 1
        itemTypes: [ADDED_TO_MERGE_QUEUE_EVENT, REMOVED_FROM_MERGE_QUEUE_EVENT]
      ) {
        nodes {
          __typename
          ... on RemovedFromMergeQueueEvent { reason actor { __typename } }
        }
      }
    }
  }
}
"""


def _removal(nodes: list[JsonObject]) -> QueueRemoval | None:
    """Read the latest of a pull request's queue events, if it is a removal.

    The queue removes as the `Bot` it runs as; any other actor is a person.
    """
    if not nodes or nodes[-1].get("__typename") != "RemovedFromMergeQueueEvent":
        return None
    reason = str(nodes[-1].get("reason") or "")
    actor = nodes[-1].get("actor") or {}
    by_person = reason == MANUAL_REMOVAL or actor.get("__typename") == "User"
    return QueueRemoval(reason, by_person)


class Merging:
    """The merge requests of `GitHub`, which supplies `_api`."""

    def _api(self, slug: str, *arguments: str, fields: JsonObject | None = None) -> str:
        raise NotImplementedError

    def merge_pull_request(
        self, slug: str, number: int, title: str, head_commit: str
    ) -> None:
        """Squash-merge a pull request, titling its commit like the pull request.

        GitHub merges only while `head_commit` is the pull request's head, so a
        commit pushed after it was checked is never merged unseen. A refusal,
        that one or a branch that is not mergeable, is raised as a `GitError`.
        """
        self._api(
            slug,
            "--method",
            "PUT",
            f"repos/{slug}/pulls/{number}/merge",
            fields={
                "merge_method": "squash",
                "commit_title": title,
                "sha": head_commit,
            },
        )

    def has_merge_queue(self, slug: str, branch: str) -> bool:
        """Whether a branch requires its pull requests to merge through a queue."""
        owner, name = slug.split("/", 1)
        payload = json.loads(
            self._api(
                slug,
                "graphql",
                "--raw-field",
                f"query={_HAS_MERGE_QUEUE}",
                "--raw-field",
                f"owner={owner}",
                "--raw-field",
                f"name={name}",
                "--raw-field",
                f"branch={branch}",
            )
        )
        return payload["data"]["repository"]["mergeQueue"] is not None

    def enqueue_pull_request(self, slug: str, pull_request: PullRequest) -> None:
        """Add a pull request to its base branch's merge queue.

        The queue merges it with the method it is set to. GitHub queues it only
        while its head is the commit Wonka checked; a refusal is raised as a
        `GitError` that carries GitHub's message.
        """
        self._api(
            slug,
            "graphql",
            "--raw-field",
            f"query={_ENQUEUE}",
            "--raw-field",
            f"id={pull_request.external_id}",
            "--raw-field",
            f"head={pull_request.head_commit}",
        )

    def merge_queue_state(self, slug: str, number: int) -> MergeQueueState:
        """Read whether a pull request waits in the merge queue, or why it left."""
        owner, name = slug.split("/", 1)
        payload = json.loads(
            self._api(
                slug,
                "graphql",
                "--raw-field",
                f"query={_QUEUE_STATE}",
                "--raw-field",
                f"owner={owner}",
                "--raw-field",
                f"name={name}",
                "--field",
                f"number={number}",
            )
        )
        pull_request = payload["data"]["repository"]["pullRequest"]
        queued = pull_request.get("mergeQueueEntry") is not None
        nodes = (pull_request.get("timelineItems") or {}).get("nodes") or []
        return MergeQueueState(
            queued=queued,
            draft=bool(pull_request.get("isDraft")),
            removal=None if queued else _removal(nodes),
        )
