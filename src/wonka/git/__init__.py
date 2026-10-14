"""Wrapper around git and the GitHub CLI.

This package is the only place in Wonka that runs `git` or `gh`.
"""

from wonka.git.github import Comment, GitHub, Issue, IssueReference, PullRequest
from wonka.git.process import GitError
from wonka.git.repository import Identity, Repository

__all__ = [
    "Comment",
    "GitError",
    "GitHub",
    "Identity",
    "Issue",
    "IssueReference",
    "PullRequest",
    "Repository",
]
