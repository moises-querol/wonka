"""Local git operations on one clone."""

from __future__ import annotations

from pathlib import Path

from wonka.git.command import GitError, execute, run

# Authenticate network operations through the GitHub CLI for this process only,
# so no token is written to the clone's configuration or the command line.
_CREDENTIALS = [
    "-c",
    "credential.helper=",
    "-c",
    "credential.helper=!gh auth git-credential",
]
_LOCAL_REFS = "refs/heads/"
_REMOTE_REFS = "refs/remotes/origin/"


class Repository:
    """A local clone and the git operations Wonka performs on it."""

    def __init__(self, path: Path, timeout: int = 300) -> None:
        self.path = path
        self.timeout = timeout

    @classmethod
    def clone(cls, url: str, path: Path, timeout: int = 300) -> Repository:
        """Clone a repository quickly by fetching file contents on demand."""
        path.parent.mkdir(parents=True, exist_ok=True)
        run(
            ["git", *_CREDENTIALS, "clone", "--filter=blob:none", url, str(path)],
            timeout=timeout,
        )
        return cls(path, timeout)

    def exists(self) -> bool:
        return (self.path / ".git").exists()

    def default_branch(self) -> str:
        head = self._git("symbolic-ref", "refs/remotes/origin/HEAD").strip()
        return head.removeprefix(_REMOTE_REFS)

    def current_branch(self) -> str:
        return self._git("branch", "--show-current").strip()

    def head_commit(self) -> str:
        return self._git("rev-parse", "HEAD").strip()

    def branches(self) -> list[str]:
        """Return local and fetched remote branch names, without duplicates."""
        references = self._git(
            "for-each-ref", "--format=%(refname)", _LOCAL_REFS, _REMOTE_REFS
        ).split()
        names = {
            reference.removeprefix(_LOCAL_REFS).removeprefix(_REMOTE_REFS)
            for reference in references
            if reference != f"{_REMOTE_REFS}HEAD"
        }
        return sorted(names)

    def branch_exists(self, name: str) -> bool:
        """Report whether a branch exists locally or among fetched remote ones."""
        return name in self.branches()

    def create_branch(self, name: str) -> None:
        """Create a branch from the current commit and switch to it."""
        self._git("switch", "--create", name)

    def checkout(self, name: str) -> None:
        """Switch to a branch, creating it from the remote one when needed."""
        self._git("switch", name)

    def fetch(self) -> None:
        self._git("fetch", "--prune", "origin", network=True)

    def pull(self, branch: str | None = None) -> None:
        """Bring a branch up to date with its remote, keeping local work.

        Switches to `branch` first when given. Local commits are replayed on
        top of the remote ones. A branch that was never pushed is left as is.
        """
        self.fetch()
        if branch and branch != self.current_branch():
            self.checkout(branch)
        remote = f"origin/{self.current_branch()}"
        if self._has_reference(f"refs/remotes/{remote}"):
            self._rebase(remote)

    def rebase_onto_default(self) -> bool:
        """Rebase the current branch onto the remote default branch.

        Returns whether the branch head changed. Conflicts abort the rebase.
        """
        self.fetch()
        before = self.head_commit()
        self._rebase(f"origin/{self.default_branch()}")
        return self.head_commit() != before

    def push(self, force_with_lease: bool = False) -> None:
        """Push the current branch and track it on the remote."""
        arguments = ["push", "--set-upstream", "origin", self.current_branch()]
        if force_with_lease:
            arguments.append("--force-with-lease")
        self._git(*arguments, network=True)

    def has_changes(self) -> bool:
        """Report whether the working tree differs from the last commit."""
        return bool(self._git("status", "--porcelain").strip())

    def commit(self, message: str) -> str:
        """Commit every change in the working tree and return the new commit."""
        self._git("add", "--all")
        self._git("commit", "--message", message)
        return self.head_commit()

    def diff(self, base: str = "HEAD") -> str:
        """Return the working tree's changes against a commit, new files included.

        Stages every change so that new files are part of the comparison.
        """
        self._git("add", "--all")
        return self._git("diff", "--cached", base)

    def changed_files(self, base: str) -> list[str]:
        """Return the paths that differ from a commit, new files included."""
        self._git("add", "--all")
        names = self._git("diff", "--cached", "--name-only", "-z", base).split("\0")
        return [name for name in names if name]

    def commits_ahead(self, base: str) -> int:
        """Count the commits on the current branch that a commit does not have."""
        return int(self._git("rev-list", "--count", f"{base}..HEAD"))

    def tracked_files(self) -> list[Path]:
        """Return the files git tracks, as paths relative to the repository."""
        names = self._git("ls-files", "-z").split("\0")
        return [Path(name) for name in names if name]

    def _git(self, *arguments: str, network: bool = False) -> str:
        options = _CREDENTIALS if network else []
        return run(["git", *options, *arguments], cwd=self.path, timeout=self.timeout)

    def _has_reference(self, reference: str) -> bool:
        result = execute(
            ["git", "show-ref", "--verify", "--quiet", reference],
            cwd=self.path,
            timeout=self.timeout,
        )
        return result.returncode == 0

    def _rebase(self, upstream: str) -> None:
        result = execute(
            ["git", "rebase", "--autostash", upstream],
            cwd=self.path,
            timeout=self.timeout,
        )
        if result.returncode:
            execute(["git", "rebase", "--abort"], cwd=self.path, timeout=self.timeout)
            raise GitError(
                f"Could not rebase {self.current_branch()} onto {upstream}. "
                "Resolve the conflicts in the clone and run the command again."
            )
