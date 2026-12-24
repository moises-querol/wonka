"""Local git operations on one clone."""

from __future__ import annotations

import logging
import shutil
import subprocess
from collections.abc import Callable, Collection, Sequence
from dataclasses import dataclass
from functools import partial
from pathlib import Path
from typing import Literal

from wonka import confined
from wonka.git import protected, submodules
from wonka.git.committed import CommittedFile, read_file, read_path
from wonka.git.conflicts import CONFLICT_MARKER, conflict_ranges, missing_stages
from wonka.git.process import CREDENTIALS, GitError, execute, retried, run
from wonka.git.protected import ProtectedChangeError
from wonka.git.submodules import SubmoduleChangeError

_LOCAL_REFS = "refs/heads/"
_TEMPLATE_FOLDERS = (".github", "", "docs")
_TEMPLATE_NAMES = ("pull_request_template.md", "PULL_REQUEST_TEMPLATE.md")
# Files in which a repository tells contributors and agents how to work on it.
_GUIDELINE_FILES = (
    "AGENTS.md",
    "CLAUDE.md",
    "CONTRIBUTING.md",
    ".github/CONTRIBUTING.md",
    "docs/CONTRIBUTING.md",
    ".github/copilot-instructions.md",
)
# Folders whose subfolders each hold an Agent Skill, with its SKILL.md.
_SKILL_FOLDERS = (".agents/skills", ".claude/skills")
_REMOTE_REFS = "refs/remotes/origin/"
# Where git keeps a rebase that stopped partway, by the backend that ran it.
_REBASE_STATE = ("rebase-merge", "rebase-apply")
Credentials = Callable[[], dict[str, str]]
# How a branch behind its base catches up: replayed onto it, or merged with it.
UpdateMethod = Literal["rebase", "merge"]
logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class Identity:
    """The name and email git records on commits."""

    name: str
    email: str


@dataclass(frozen=True)
class Conflict:
    """Where an update stopped and the files that conflict.

    For a rebase, `commit` is the commit it replays; for a merge, the base
    branch's commit being merged. `deleted_by_branch` and `deleted_by_base` are
    the files one side deleted and the other changed: git leaves the changed
    copy in the clone, with no conflict markers.
    """

    commit: str
    subject: str
    files: tuple[str, ...]
    deleted_by_branch: tuple[str, ...] = ()
    deleted_by_base: tuple[str, ...] = ()


class Repository:
    """A local clone and the git operations Wonka performs on it."""

    def __init__(
        self,
        path: Path,
        timeout: int = 300,
        identity: Identity | None = None,
        credentials: Credentials | None = None,
        base: str | None = None,
    ) -> None:
        """Wrap the clone at a path.

        `base` is the branch work starts from and goes back to; without one it
        is the remote's default branch.

        With an `identity`, commits made here are authored and committed under
        it, and commits replayed by a rebase are committed under it, instead of
        under the user's own git configuration.

        `credentials` returns the variables that git commands add to their
        environment, such as a token of the account Wonka acts as. Every git
        command gets them, since a local one may download objects the partial
        clone lacks. It is called for each command, so a token can be renewed
        in between.
        """
        self.path = path
        self.timeout = timeout
        self.identity = identity
        self.credentials = credentials or dict
        self.base = base

    @classmethod
    def clone(
        cls,
        url: str,
        path: Path,
        timeout: int = 300,
        identity: Identity | None = None,
        credentials: Credentials | None = None,
        base: str | None = None,
    ) -> Repository:
        """Clone a repository quickly by fetching file contents on demand.

        A clone that fails leaves nothing behind, even one killed at its time
        limit, so a later attempt does not find a partial clone at `path`.
        """
        repository = cls(path, timeout, identity, credentials, base)
        path.parent.mkdir(parents=True, exist_ok=True)
        fresh = not path.exists()

        def attempt() -> str:
            try:
                return run(
                    [
                        "git",
                        "clone",
                        "--filter=blob:none",
                        url,
                        str(path),
                    ],
                    timeout=timeout,
                    environment={**CREDENTIALS, **repository.credentials()},
                )
            except GitError:
                if fresh:
                    shutil.rmtree(path, ignore_errors=True)
                raise

        retried(attempt)
        return repository

    @classmethod
    def open_or_clone(
        cls,
        url: str,
        path: Path,
        timeout: int = 300,
        identity: Identity | None = None,
        credentials: Credentials | None = None,
        base: str | None = None,
    ) -> Repository:
        """Return the clone at a path, cloning the repository there when missing.

        A rebase or merge that an interrupted call left in an existing clone is
        aborted first, which restores the branch and the work in progress it
        had.
        """
        repository = cls(path, timeout, identity, credentials, base)
        if not repository.exists():
            return cls.clone(url, path, timeout, identity, credentials, base)
        if repository._rebase_in_progress() or repository._merge_in_progress():
            logger.debug("update: aborting one left behind by an interrupted call")
            repository.abort_update()
        return repository

    def exists(self) -> bool:
        return (self.path / ".git").exists()

    def default_branch(self) -> str:
        head = self._git("symbolic-ref", "refs/remotes/origin/HEAD").strip()
        return head.removeprefix(_REMOTE_REFS)

    def base_branch(self) -> str:
        """Return the branch work starts from and pull requests target."""
        return self.base or self.default_branch()

    def require_base(self) -> None:
        """Fail unless the fetched remote has the base branch."""
        if not self._has_reference(f"{_REMOTE_REFS}{self.base_branch()}"):
            url = self._git("remote", "get-url", "origin").strip()
            raise GitError(
                f"The repository {url} has no branch {self.base_branch()!r}."
            )

    def current_branch(self) -> str:
        return self._git("branch", "--show-current").strip()

    def head_commit(self) -> str:
        return self._git("rev-parse", "HEAD").strip()

    def base_commit(self) -> str:
        """Return the fetched remote base branch's latest commit."""
        return self._git("rev-parse", self._remote_base()).strip()

    def base_tree(self) -> str:
        """Return the hash of the remote base branch's files, its tree."""
        return self.tree(self._remote_base())

    def tree(self, commit: str = "HEAD") -> str:
        """Return the hash of a commit's files, its tree."""
        return self._git("rev-parse", f"{commit}^{{tree}}").strip()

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

    def find_branch(self, prefix: str) -> str | None:
        """Return a local or fetched remote branch whose name starts with a prefix."""
        return next((name for name in self.branches() if name.startswith(prefix)), None)

    def switch_to_branch(self, name: str) -> None:
        """Switch to a branch and move it to its remote one.

        The remote branch is the source of truth: whatever a person pushed,
        amended or force-pushed there is what the work goes on from. Commits
        only in the clone and uncommitted changes are dropped, never rebased
        or merged onto it. A branch never pushed is left as it is, and a new
        branch is created from the up-to-date base one.
        """
        self.fetch()
        if self.branch_exists(name):
            self._follow_remote(name)
            return
        self._follow_remote(self.base_branch())
        self.create_branch(name)

    def create_branch(self, name: str) -> None:
        """Create a branch from the current commit and switch to it."""
        self._git("switch", "--create", name)

    def checkout(self, name: str) -> None:
        """Switch to a branch, creating it from the remote one when needed."""
        self._git("switch", name)

    def fetch(self) -> None:
        # Not in a submodule, whose repository code run in the clone may have made.
        self._git("fetch", "--prune", "--no-recurse-submodules", "origin", network=True)

    def switch_to_base(self) -> None:
        """Switch to the base branch and bring it up to date with its remote."""
        self.fetch()
        self._follow_remote(self.base_branch())

    def update_onto_base(self, method: UpdateMethod = "rebase") -> bool:
        """Bring the current branch up to date with the remote base branch.

        Returns whether it applied. An update that conflicts is aborted, which
        leaves the branch as it was.
        """
        self.fetch()
        if self.start_update(method) is None:
            return True
        self.abort_update()
        return False

    def conflicts_with_base(self) -> bool:
        """Report whether merging the fetched base branch would conflict.

        The merge happens in memory with `git merge-tree` (git 2.38 or later),
        so the branch and its working tree stay as they are. A rebase can still
        stop on a commit when the merge would not, and the reverse.
        """
        result = execute(
            ["git", "merge-tree", "--write-tree", self._remote_base(), "HEAD"],
            cwd=self.path,
            timeout=self.timeout,
            environment=self._environment(),
        )
        if result.returncode not in (0, 1):
            detail = result.stderr.strip() or result.stdout.strip()
            raise GitError(f"git failed: {detail}")
        return result.returncode == 1

    def start_update(self, method: UpdateMethod = "rebase") -> Conflict | None:
        """Start rebasing onto, or merging, the fetched base branch.

        Returns where it stops, or None when it is done. A merge is committed
        under the identity, as a merge commit unless it fast-forwards.
        """
        command = ["rebase"] if method == "rebase" else ["merge", "--no-edit"]
        return self._stop(
            execute(
                ["git", *command, "--autostash", self._remote_base()],
                cwd=self.path,
                timeout=self.timeout,
                environment=self._environment(author=method == "merge"),
            )
        )

    def continue_update(self) -> Conflict | None:
        """Stage the resolved files and go on; return where it stops next.

        A merge is committed and has nothing left. A rebase replays the rest,
        dropping a commit the resolution left with no changes of its own, as
        git would ask a person to do.
        """
        self._stage_all()
        if self._merge_in_progress():
            self._git("-c", "core.editor=true", "merge", "--continue", author=True)
            return None
        nothing_staged = self._succeeds("diff", "--cached", "--quiet")
        action = "--skip" if nothing_staged else "--continue"
        return self._stop(
            execute(
                ["git", "-c", "core.editor=true", "rebase", action],
                cwd=self.path,
                timeout=self.timeout,
                environment=self._environment(),
            )
        )

    def abort_update(self) -> None:
        """Stop a rebase or merge in progress and return the branch to where it was."""
        self._git("merge" if self._merge_in_progress() else "rebase", "--abort")

    def conflict_markers(self, files: Sequence[str]) -> list[str]:
        """Return the files that still hold conflict markers.

        A file that no longer exists holds none.
        """
        return [
            name
            for name in files
            if (text := confined.read_text(self.path, name)) is not None
            and CONFLICT_MARKER.search(text)
        ]

    def conflict_hunks(self, files: Sequence[str]) -> str:
        """Return each conflict in files, with the lines around it and their range."""
        hunks = []
        for name in files:
            text = confined.read_text(self.path, name)
            if text is None:
                continue
            lines = text.split("\n")
            hunks += [
                f"{name}, lines {first + 1} to {last}:\n" + "\n".join(lines[first:last])
                for first, last in conflict_ranges(lines)
            ]
        return "\n\n".join(hunks)

    def remove_deleted(self, conflict: Conflict) -> None:
        """Remove what git left of the files one side of a conflict deleted."""
        for name in (*conflict.deleted_by_branch, *conflict.deleted_by_base):
            # A folder is a submodule, whose conflict stops the update.
            if not (self.path / name).is_dir():
                (self.path / name).unlink(missing_ok=True)

    def commit_patch(self, commit: str, files: Sequence[str]) -> str:
        """Return a commit's message, the files it changed, and its changes to files."""
        summary = self._git("show", "--format=%B", "--stat", commit)
        return summary + self._git("show", "--format=", "--patch", commit, "--", *files)

    def range_diff(self, before: str) -> str:
        """Return how rebasing changed the branch's commits, from its old head.

        The highest creation factor pairs a commit with its rebased copy however
        much its resolution rewrote it; otherwise git shows them as unrelated.
        """
        base = self._remote_base()
        fork = self._git("merge-base", before, base).strip()
        return self._git(
            "range-diff",
            "--no-color",
            "--creation-factor=100",
            f"{fork}..{before}",
            f"{base}..HEAD",
        )

    def base_changes(self, files: Sequence[str]) -> str:
        """Return what the base branch changed in files since the branch left it.

        Meant for an update in progress: a rebase records the commit the branch
        was at before it started, and a merge has the branch at HEAD.
        """
        start = "HEAD" if self._merge_in_progress() else self._rebase_origin()
        return self._git("diff", f"{start}...{self._remote_base()}", "--", *files)

    def branch_changes(self, files: Sequence[str]) -> str:
        """Return what the branch changed in files since it left the base branch.

        Meant for a merge in progress.
        """
        return self._git("diff", "MERGE_HEAD...HEAD", "--", *files)

    def push(self) -> None:
        """Push the current branch and track it on the remote.

        A branch that only adds to what the remote has is pushed as it is. One
        whose history a rebase rewrote is forced, and only when the remote
        branch is still at the commit last fetched, so nobody's push is lost.
        A change `check_protected` refuses raises its error instead.
        """
        self.check_protected()
        branch = self.current_branch()
        arguments = ["push", "--set-upstream", "origin", branch]
        remote = f"{_REMOTE_REFS}{branch}"
        if self._has_reference(remote) and not self._succeeds(
            "merge-base", "--is-ancestor", remote, "HEAD"
        ):
            fetched = self._git("rev-parse", remote).strip()
            arguments.append(f"--force-with-lease={branch}:{fetched}")
        self._git(*arguments, network=True)

    def is_pushed(self) -> bool:
        """Whether the fetched remote branch already holds the branch's changes.

        Commits are compared by their changes, leaving out the base branch's,
        so a branch only rebased onto or merged with the base holds nothing new.
        """
        remote = f"{_REMOTE_REFS}{self.current_branch()}"
        if not self._has_reference(remote):
            return False
        cherry = self._git("cherry", remote, "HEAD", self._remote_base())
        return not any(line.startswith("+") for line in cherry.splitlines())

    def has_changes(self) -> bool:
        """Report whether the working tree differs from the last commit."""
        return bool(self._git("status", "--porcelain", submodules.STAY_OUTSIDE).strip())

    def dirty_files(self) -> set[str]:
        """Return the paths that differ from the last commit, new files included."""
        entries = self._git(
            "status",
            "--porcelain",
            "-z",
            "--untracked-files=all",
            "--no-renames",
            submodules.STAY_OUTSIDE,
        ).split("\0")
        return {entry[3:] for entry in entries if entry}

    def restore(self, names: Collection[str]) -> None:
        """Return files to their staged content, and delete those git does not track.

        An untracked git repository, whose name ends in a slash, is deleted too.
        """
        if not names:
            return
        new = set(
            self._git(
                "ls-files", "--others", "--exclude-standard", "-z", "--", *names
            ).split("\0")
        )
        for name in new & set(names):
            if name.endswith("/"):
                shutil.rmtree(self.path / name)
            else:
                (self.path / name).unlink(missing_ok=True)
        tracked = sorted(set(names) - new)
        if tracked:
            self._git("checkout", "--", *tracked)

    def working_tree(self) -> str:
        """Return the hash of the working tree's files, new files included."""
        self._stage_all()
        return self._git("write-tree").strip()

    def tree_diff(self, before: str, after: str) -> str:
        """Return what changed between two trees that `working_tree` returned."""
        return self._git("diff", before, after)

    def commit(self, message: str) -> None:
        """Commit every change in the working tree, unless one may not be published."""
        self.check_protected()
        self._git("add", "--all")
        self._git("commit", "--message", message, author=True)

    def has_foreign_commit(self, head: str = "HEAD") -> bool:
        """Whether `head` holds a commit since the base branch others wrote.

        A commit is someone else's when its author's email is not the one git
        signs Wonka's commits with. A `head` the clone does not hold counts as
        someone else's, since its authors cannot be read.
        """
        if not self._succeeds("cat-file", "-e", f"{head}^{{commit}}"):
            return True
        base = self._git("merge-base", self._remote_base(), head).strip()
        own = self._own_email()
        authors = self._git("log", "--no-merges", "--format=%ae", f"{base}..{head}")
        return any(author != own for author in authors.split())

    def squash(self, message: str) -> bool:
        """Fold the branch's commits since the base branch into one commit.

        Returns whether it squashed. A branch of one commit, or with a commit
        someone else wrote, is left as it is. Merges of the base branch are
        folded in too, so the new commit's parent is where they left it.
        """
        base = self._git("merge-base", self._remote_base(), "HEAD").strip()
        if int(self._git("rev-list", "--count", f"{base}..HEAD")) < 2:
            return False
        if self.has_foreign_commit():
            logger.debug("squash: someone else wrote a commit; left as it is")
            return False
        self.check_protected()
        self._git("reset", "--soft", base)
        self._git("commit", "--message", message, author=True)
        return True

    def discard_changes(self, commit: str = "HEAD") -> None:
        """Return the branch and its files to a commit, removing new files.

        Untracked git repositories and files left in a submodule's folder are
        removed too. Files git ignores, such as a virtual environment, are kept.
        """
        self._reset(commit)

    def diff(self, files: Sequence[str] = ()) -> str:
        """Return the working tree's changes against the remote base branch.

        Stages every change so that new files are part of the comparison. Given
        files, only their changes are returned.
        """
        self._stage_all()
        return self._git("diff", "--cached", self._remote_base(), "--", *files)

    def uncommitted_diff(self) -> str:
        """Return the working tree's changes against the last commit, new files too."""
        self._stage_all()
        return self._git("diff", "--cached", "HEAD")

    def changed_files(self) -> list[str]:
        """Return the paths that differ from the remote base branch."""
        return self._staged_names(self._remote_base())

    def commits_ahead(self) -> int:
        """Count the commits the remote base branch does not have."""
        return int(self._git("rev-list", "--count", f"{self._remote_base()}..HEAD"))

    def files(self) -> list[Path]:
        """Return tracked and new files that git does not ignore, sorted.

        Paths are relative to the clone. Files deleted from it are left out.
        """
        names = self._git(
            "ls-files", "--cached", "--others", "--exclude-standard", "-z"
        ).split("\0")
        return sorted(
            Path(name) for name in set(names) if name and (self.path / name).is_file()
        )

    def pull_request_template(self) -> str | None:
        """Return the repository's pull request template, when it has one.

        A link, or a template under a linked folder, is skipped.
        """
        for folder in _TEMPLATE_FOLDERS:
            for name in _TEMPLATE_NAMES:
                text = confined.read_text(self.path, Path(folder, name))
                if text is not None:
                    return text
        return None

    def has_workflows(self) -> bool:
        """Whether the clone has any GitHub Actions workflow file."""
        return any(path.parts[:2] == (".github", "workflows") for path in self.files())

    def default_branch_file(self, name: str, limit: int) -> CommittedFile | None:
        """Return a file at the root of the fetched default branch, or None.

        Its text is read only from a regular file of at most `limit` bytes, so
        a link, a folder, or a large file is never read.
        """
        reference = f"{_REMOTE_REFS}{self.default_branch()}"
        return read_file(self._git, reference, name, limit)

    def approved_files(self) -> tuple[Callable[[str], str | None], ...]:
        """Return readers of the commits whose packages an install may fetch.

        A path with a final slash reads as the names of that folder's folders.

        Those are the fetched remote base branch and, until the branch is
        updated onto it, the commit of it that the branch left from: its lock
        files may hold packages the base branch has since changed. Afterwards
        the two are the same commit. Either is in the remote base branch's
        history, so nothing done on the branch can approve a package.
        """
        # The full name, which no tag or local branch called `origin/…` can take.
        reference = f"{_REMOTE_REFS}{self.base_branch()}"
        base = self._git("rev-parse", reference).strip()
        fork = self._git("merge-base", base, "HEAD").strip()
        commits = dict.fromkeys((base, fork))
        return tuple(partial(read_path, self._git, commit) for commit in commits)

    def guidelines(self) -> list[tuple[str, str]]:
        """Return the repository's guideline files that exist, as path and text.

        A link, or a file under a linked folder, is skipped, so a guideline
        cannot point outside the clone.
        """
        return [
            (name, text)
            for name in _GUIDELINE_FILES
            if (text := confined.read_text(self.path, name)) is not None
        ]

    def skill_files(self) -> list[tuple[str, str]]:
        """Return the SKILL.md of each skill folder that has one, as path and text.

        A link, or a file under a linked folder, is skipped, even one that
        stays inside the clone.
        """
        return [
            (path, text)
            for folder in _SKILL_FOLDERS
            for name in confined.folder_names(self.path, folder)
            if (
                text := confined.read_text(
                    self.path, path := f"{folder}/{name}/SKILL.md"
                )
            )
            is not None
        ]

    def uncommitted_files(self) -> list[str]:
        """Return the paths the next commit would change."""
        return self._staged_names("HEAD")

    def _staged_names(self, commit: str) -> list[str]:
        """Stage every change and return the paths that differ from a commit."""
        self._stage_all()
        names = self._git("diff", "--cached", "--name-only", "-z", commit).split("\0")
        return [name for name in names if name]

    def protected_changes(self, *, committed: bool = True) -> list[str]:
        """Return the protected paths the clone changes, sorted.

        Those are uncommitted changes and, with `committed`, the changes of
        Wonka's own commits since the branch left the remote base branch, such
        as one an earlier run made before it stopped.
        """
        paths = protected.uncommitted(self._git, self._trusted())
        if committed:
            paths |= protected.committed(self._git, self._fork(), self._own_email())
        return sorted(paths)

    def submodules(self) -> list[str]:
        """Return the paths of the clone's submodules, sorted."""
        return submodules.paths(self._git)

    def submodule_changes(self, *, committed: bool = True) -> dict[str, str]:
        """Return the submodules changed and repositories made, with what is wrong.

        `committed` adds Wonka's own commits, as in `protected_changes`.
        """
        changes = submodules.uncommitted(self._git, self.path, self._trusted())
        if committed:
            own = submodules.committed(self._git, self._fork(), self._own_email())
            changes = own | changes
        return changes

    def check_protected(self, *, committed: bool = True) -> None:
        """Raise when the clone holds a change Wonka never publishes.

        That is a `ProtectedChangeError` for what `protected_changes` finds, or
        a `SubmoduleChangeError` for what `submodule_changes` does.
        """
        if paths := self.protected_changes(committed=committed):
            raise ProtectedChangeError(paths, self.path)
        if changes := self.submodule_changes(committed=committed):
            raise SubmoduleChangeError(changes, self.path)

    def _trusted(self) -> list[str]:
        """Return the commits whose content in the working tree is not a change."""
        trusted = ["HEAD"] if self._succeeds("rev-parse", "--verify", "HEAD") else []
        if self._merge_in_progress():
            trusted.append("MERGE_HEAD")
        if self._rebase_in_progress():
            trusted.append("REBASE_HEAD")
        return trusted

    def _fork(self) -> str:
        """Return the commit where the branch left the remote base branch."""
        return self._git("merge-base", self._remote_base(), "HEAD").strip()

    def _stage_all(self) -> None:
        """Stage every change, unless `check_protected` refuses one."""
        self.check_protected(committed=False)
        self._git("add", "--all")

    def _own_email(self) -> str:
        """Return the email git authors Wonka's commits with."""
        ident = self._git("var", "GIT_AUTHOR_IDENT", author=True)
        return ident.partition("<")[2].partition(">")[0]

    def _remote_base(self) -> str:
        return f"origin/{self.base_branch()}"

    def _follow_remote(self, branch: str) -> None:
        """Switch to a branch and move it to its fetched remote, if it has one.

        A branch with no remote, or already at it, keeps its uncommitted
        changes, the unfinished work a later run resumes. Otherwise uncommitted
        changes are dropped, and so are commits only the clone holds, which are
        logged. Files git ignores are kept.
        """
        if branch != self.current_branch():
            self.discard_changes()
            self.checkout(branch)
        if not self._has_reference(f"{_REMOTE_REFS}{branch}"):
            return
        remote = f"origin/{branch}"
        if self.head_commit() == self._git("rev-parse", remote).strip():
            return
        dropped = self._git("log", "--format=%h %s", f"{remote}..HEAD").strip()
        if dropped:
            logger.info(
                "Dropped commits that only the clone held, to match branch %s:\n%s",
                remote,
                dropped,
            )
        self._reset(remote)

    def _reset(self, commit: str) -> None:
        """Move the branch and its files to a commit, keeping ignored files."""
        submodules.remove_links(self._git, self.path)
        self._git("reset", "--hard", commit)
        # Forced twice, or git keeps the repositories inside the clone.
        self._git("clean", "--force", "--force", "-d")
        submodules.discard(self._git, self.path)

    def _environment(self, author: bool = False) -> dict[str, str]:
        """Authenticate the command, and name the identity as committer.

        Any command may download objects the partial clone lacks, so each one
        carries the credentials. The identity is also the author of a new
        commit; the author of existing commits must survive a rebase, so it is
        only set when a commit is created.
        """
        # Asked for each command: a token may expire during a run.
        environment = {**CREDENTIALS, **self.credentials()}
        if self.identity is None:
            return environment
        roles = ("COMMITTER", "AUTHOR") if author else ("COMMITTER",)
        for role in roles:
            environment[f"GIT_{role}_NAME"] = self.identity.name
            environment[f"GIT_{role}_EMAIL"] = self.identity.email
        return environment

    def _git(self, *arguments: str, network: bool = False, author: bool = False) -> str:
        def attempt() -> str:
            return run(
                ["git", *arguments],
                cwd=self.path,
                timeout=self.timeout,
                environment=self._environment(author),
            )

        # A repeated push is safe: git finds the remote already up to date
        # before it checks a lease.
        return retried(attempt) if network else attempt()

    def _succeeds(self, *arguments: str) -> bool:
        """Run a git command that answers yes or no through its exit code."""
        result = execute(
            ["git", *arguments],
            cwd=self.path,
            timeout=self.timeout,
            environment=self._environment(),
        )
        return result.returncode == 0

    def _has_reference(self, reference: str) -> bool:
        return self._succeeds("show-ref", "--verify", "--quiet", reference)

    def _stop(self, result: subprocess.CompletedProcess[str]) -> Conflict | None:
        """Return the conflict an update stopped on, or None if it finished.

        An update that failed to start, or stopped for any other reason, raises.
        """
        if not result.returncode:
            return None
        detail = result.stderr.strip() or result.stdout.strip()
        merging = self._merge_in_progress()
        if not (merging or self._rebase_in_progress()):
            raise GitError(f"git failed: {detail}")
        names = self._git("diff", "--name-only", "--diff-filter=U", "-z").split("\0")
        files = tuple(name for name in names if name)
        if not files:
            self.abort_update()
            raise GitError(f"git failed: {detail}")
        if merging:
            commit = self._git("rev-parse", "MERGE_HEAD").strip()
            subject = f"Merge {self.base_branch()} into {self.current_branch()}"
        else:
            commit = self._git("rev-parse", "REBASE_HEAD").strip()
            subject = self._git("log", "-1", "--format=%s", commit).strip()
        logger.debug("update: %s conflicts in %s", commit[:12], ", ".join(files))
        # The index holds each side of a conflict: ours as stage 2, theirs as 3.
        # A rebase's ours is the base branch; a merge's is the branch.
        ours, theirs = missing_stages(self._git("ls-files", "--unmerged", "-z"))
        by_branch, by_base = (ours, theirs) if merging else (theirs, ours)
        return Conflict(
            commit,
            subject,
            files,
            tuple(by_branch - by_base),
            tuple(by_base - by_branch),
        )

    def _rebase_origin(self) -> str:
        """The commit the branch was at when the rebase in progress started."""
        for name in _REBASE_STATE:
            path = self.path / ".git" / name / "orig-head"
            if path.is_file():
                return path.read_text(encoding="utf-8").strip()
        raise GitError("No rebase is in progress.")

    def _rebase_in_progress(self) -> bool:
        return any((self.path / ".git" / name).exists() for name in _REBASE_STATE)

    def _merge_in_progress(self) -> bool:
        return (self.path / ".git" / "MERGE_HEAD").exists()
