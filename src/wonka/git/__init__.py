"""Wrapper around git and the GitHub CLI.

This package is the only place in Wonka that runs `git` or `gh`.
"""

from wonka.git.account import (
    Account,
    AppError,
    GitHubApp,
    UnreachableError,
    UserAccount,
)
from wonka.git.github import GitHub, NotFoundError
from wonka.git.host import GITHUB_COM, GitHubHost
from wonka.git.payloads import FINAL_STATUS_STATES
from wonka.git.process import GitError, default_branch, is_passing, remote_has_branch
from wonka.git.protected import ProtectedChangeError, is_protected
from wonka.git.records import (
    ASSOCIATIONS,
    Check,
    Comment,
    Issue,
    IssueReference,
    LabelledIssue,
    MergeQueueState,
    PullRequest,
    PullRequestFile,
    QueueRemoval,
    RepositoryReference,
    ReviewThread,
    Trust,
    is_slug,
)
from wonka.git.repository import Conflict, Identity, Repository, UpdateMethod
from wonka.git.statuses import READ_CHECK_CONTEXT

__all__ = [
    "ASSOCIATIONS",
    "FINAL_STATUS_STATES",
    "GITHUB_COM",
    "READ_CHECK_CONTEXT",
    "Account",
    "AppError",
    "Check",
    "Comment",
    "Conflict",
    "GitError",
    "GitHub",
    "GitHubApp",
    "GitHubHost",
    "Identity",
    "Issue",
    "IssueReference",
    "LabelledIssue",
    "MergeQueueState",
    "NotFoundError",
    "ProtectedChangeError",
    "PullRequest",
    "PullRequestFile",
    "QueueRemoval",
    "Repository",
    "RepositoryReference",
    "ReviewThread",
    "Trust",
    "UnreachableError",
    "UpdateMethod",
    "UserAccount",
    "default_branch",
    "is_passing",
    "is_protected",
    "is_slug",
    "remote_has_branch",
]
