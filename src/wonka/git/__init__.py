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
from wonka.git.github import GitHub
from wonka.git.host import GITHUB_COM, GitHubHost
from wonka.git.payloads import FINAL_STATUS_STATES
from wonka.git.process import (
    GitError,
    NotFoundError,
    UnavailableError,
    default_branch,
    is_passing,
    remote_has_branch,
)
from wonka.git.protected import ProtectedChangeError, is_protected
from wonka.git.records import (
    ASSOCIATIONS,
    ISSUE_FORM,
    REPOSITORY_FORM,
    Check,
    Comment,
    Issue,
    IssueReference,
    LabelledIssue,
    MergeQueueState,
    PullRequest,
    PullRequestFile,
    PullRequestTimes,
    Pusher,
    QueueRemoval,
    RepositoryReference,
    RequiredCheck,
    ReviewThread,
    Trust,
    is_slug,
)
from wonka.git.repository import Conflict, Identity, Repository, UpdateMethod
from wonka.git.submodules import SubmoduleChangeError, containing

__all__ = [
    "ASSOCIATIONS",
    "FINAL_STATUS_STATES",
    "GITHUB_COM",
    "ISSUE_FORM",
    "REPOSITORY_FORM",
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
    "PullRequestTimes",
    "Pusher",
    "QueueRemoval",
    "Repository",
    "RepositoryReference",
    "RequiredCheck",
    "ReviewThread",
    "SubmoduleChangeError",
    "Trust",
    "UnavailableError",
    "UnreachableError",
    "UpdateMethod",
    "UserAccount",
    "containing",
    "default_branch",
    "is_passing",
    "is_protected",
    "is_slug",
    "remote_has_branch",
]
