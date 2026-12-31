"""The code host and git wrappers.

This package is the only place in Wonka that runs `git` or `gh`. `Forge` is
the interface of the host Wonka acts on; `wonka.git.github.GitHub` is its
only implementation today.
"""

from wonka.git.account import (
    Account,
    AppError,
    GitHubApp,
    UnreachableError,
    UserAccount,
)
from wonka.git.forge import Forge
from wonka.git.host import DEFAULT_HOST, Host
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
    PullRequestState,
    PullRequestTimes,
    Pusher,
    QueueRemoval,
    RepositoryReference,
    RequiredCheck,
    ReviewThread,
    Terms,
    Trust,
    is_slug,
)
from wonka.git.repository import Conflict, Identity, Repository, UpdateMethod
from wonka.git.submodules import SubmoduleChangeError, containing

__all__ = [
    "ASSOCIATIONS",
    "DEFAULT_HOST",
    "FINAL_STATUS_STATES",
    "ISSUE_FORM",
    "REPOSITORY_FORM",
    "Account",
    "AppError",
    "Check",
    "Comment",
    "Conflict",
    "Forge",
    "GitError",
    "GitHubApp",
    "Host",
    "Identity",
    "Issue",
    "IssueReference",
    "LabelledIssue",
    "MergeQueueState",
    "NotFoundError",
    "ProtectedChangeError",
    "PullRequest",
    "PullRequestFile",
    "PullRequestState",
    "PullRequestTimes",
    "Pusher",
    "QueueRemoval",
    "Repository",
    "RepositoryReference",
    "RequiredCheck",
    "ReviewThread",
    "SubmoduleChangeError",
    "Terms",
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
