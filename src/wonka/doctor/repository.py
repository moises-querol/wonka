"""The doctor's read-only checks of one repository."""

from __future__ import annotations

import tomllib
from dataclasses import dataclass

from wonka import settings
from wonka.config import RepositorySettings
from wonka.doctor.checklist import Checklist, State
from wonka.git import (
    Account,
    AppError,
    GitError,
    GitHub,
    GitHubApp,
    IssueReference,
    NotFoundError,
    RepositoryReference,
    default_branch,
    remote_has_branch,
)
from wonka.repository_settings import describe, load_remote
from wonka.toolchain import (
    CUSTOM,
    GO,
    NODE,
    NODE_LOCK,
    NODE_PACKAGE,
    PYTHON,
    ROOT,
    RUST,
    RUST_LOCK,
    RUST_MANIFEST,
    Reader,
    ToolchainError,
    custom_image,
    names_commands,
    package_scripts,
    subfolders,
    toolchain_image,
    uncovered,
    uncovered_warning,
    undetected,
)


def _credentials(
    checklist: Checklist, slug: str, account: Account | None
) -> dict[str, str] | None:
    """Return the variables that reach the repository, or None when none can."""
    if account is None:
        return None
    try:
        return account.environment(slug)
    except AppError as error:
        checklist.add(State.FAIL, "GitHub App repository installation", str(error))
        return None


def check_repository(
    checklist: Checklist,
    reference: IssueReference | RepositoryReference,
    account: Account | None,
) -> None:
    """Run every read-only check of one repository, and the ones it cannot run."""
    environment = _credentials(checklist, reference.slug, account)
    if account is None or environment is None:
        for name in _repository_check_names(reference):
            checklist.add(
                State.NOT_VERIFIED,
                name,
                "GitHub authentication or App installation was not verified",
            )
    else:
        with settings.repository_scope():
            _repository_reads(checklist, GitHub(account), reference, environment)
    checklist.add(
        State.NOT_VERIFIED,
        "push permission",
        "a read-only dry run cannot prove permission to push a branch",
    )
    checklist.add(
        State.NOT_VERIFIED,
        "pull request creation",
        "a read-only dry run cannot prove permission to create a pull request",
    )


def _repository_reads(
    checklist: Checklist,
    github: GitHub,
    reference: IssueReference | RepositoryReference,
    environment: dict[str, str],
) -> None:
    slug = reference.slug
    if isinstance(reference, IssueReference):
        checklist.run(
            "issue read",
            lambda: (
                f"read issue #{reference.number}: "
                f"{github.issue_details(reference).title}"
            ),
            "Grant read access to issues on this repository.",
        )
        checklist.run(
            "issue comments read",
            lambda: f"read {len(github.issue_comments(reference))} comments",
            "Grant read access to issues and their comments.",
        )
    branch: str | None = None

    def remote() -> str:
        nonlocal branch
        branch = default_branch(reference.clone_url, environment=environment)
        return f"clone access verified; default branch is {branch}"

    checklist.run(
        "repository clone access",
        remote,
        "Grant repository contents read access and check the URL and credentials.",
    )
    if branch is None:
        checklist.add(
            State.NOT_VERIFIED, _SETTINGS_CHECK, "the default branch is unknown"
        )
    else:
        _settings_check(checklist, github, slug, branch)
    base = settings.base_branch()
    if base and branch is not None:

        def find_base(base: str = base) -> str:
            nonlocal branch
            branch = None
            if not remote_has_branch(
                reference.clone_url, base, environment=environment
            ):
                raise GitError(f"{slug} has no branch {base!r}")
            branch = base
            return f"base branch {base} exists"

        checklist.run(
            "base branch present",
            find_base,
            "Set [github] base_branch to a branch of the repository, or remove it.",
        )
    checklist.run(
        "pull requests read",
        lambda: f"read {len(github.pull_requests(slug))} open pull requests",
        "Grant pull requests read access on this repository.",
    )
    _issue_writes(checklist, github, slug)
    if branch is None:
        for name in (
            "check runs read",
            _REQUIRED_CHECK,
            *_LOCK_CHECK_NAMES,
            *_FOLDER_CHECK_NAMES,
            _IMAGES_CHECK,
        ):
            checklist.add(
                State.NOT_VERIFIED, name, "the base branch could not be found"
            )
        return
    checklist.run(
        "check runs read",
        lambda branch=branch: (
            f"read {len(github.checks(slug, branch))} check runs on {branch}"
        ),
        "Grant checks read access on this repository.",
    )
    _required_checks(checklist, github, slug, branch)
    folders = _folder_checks(checklist, github, slug, branch)
    root = _lock_checks(checklist, github, slug, branch, folders or {})
    if folders is not None:
        kinds = {*folders.values(), *([root] if root else [])}
        _languages_check(checklist, github, slug, kinds)
    _images_check(checklist, github, slug, branch, {ROOT: root} | (folders or {}))


_REQUIRED_CHECK = "required checks read"


def _required_checks(
    checklist: Checklist, github: GitHub, slug: str, branch: str
) -> None:
    """Read the status checks the base branch requires, which green waits for.

    Wonka works without them, judging only the checks that reported, so a
    refusal warns instead of failing.
    """
    try:
        required = github.required_checks(slug, branch)
    except GitError as error:
        checklist.add(
            State.WARN,
            _REQUIRED_CHECK,
            f"{str(error).rstrip('.')}. Grant contents and metadata read access "
            "on this repository; until then a required check that has not "
            "reported does not hold the pull request back.",
        )
        return
    names = ", ".join(check.name for check in required)
    checklist.add(
        State.PASS,
        _REQUIRED_CHECK,
        f"{branch} requires these status checks: {names}"
        if required
        else f"{branch} requires no status check",
    )


_SETTINGS_CHECK = "repository settings"


def _settings_check(
    checklist: Checklist, github: GitHub, slug: str, branch: str
) -> None:
    """Apply the default branch's `.wonka.yaml` to the checks that follow.

    Reports the settings it resolves to with their sources, or its errors,
    which leave the operator's settings in force as in a step.
    """
    try:
        loaded = load_remote(github, slug, branch, settings.config())
    except GitError as error:
        checklist.add(
            State.FAIL,
            _SETTINGS_CHECK,
            f"{error}. Grant contents read access on this repository.",
        )
        return
    settings.use_repository(loaded.file)
    if loaded.problems:
        checklist.add(
            State.FAIL,
            _SETTINGS_CHECK,
            f"{' '.join(loaded.problems)}; steps use the operator's settings "
            f"until it is fixed. {describe(loaded)}",
        )
    else:
        checklist.add(State.PASS, _SETTINGS_CHECK, describe(loaded))


_ISSUE_WRITES_CHECK = "issue, sub-issue, and blocked-by creation"
# The repository roles that may add sub-issues and blocked-by links.
_LINKING_ROLES = frozenset({"triage", "push", "maintain", "admin"})


def _issue_writes(checklist: Checklist, github: GitHub, slug: str) -> None:
    """Check that Wonka may file a split's pieces as linked sub-issues here.

    Nothing is written: the repository's settings and the token's grants say
    whether issues, sub-issues, and blocked-by links can be created.
    """
    try:
        has_issues, roles = github.repository_access(slug)
        granted = (
            github.account.permissions(slug).get("issues")
            if isinstance(github.account, GitHubApp)
            else None
        )
    except (GitError, AppError) as error:
        checklist.add(State.FAIL, _ISSUE_WRITES_CHECK, f"{error}")
        return
    if not has_issues:
        checklist.add(
            State.FAIL,
            _ISSUE_WRITES_CHECK,
            f"{slug} has issues turned off; turn them on in its settings so "
            "Wonka can file a split's pieces there.",
        )
    elif isinstance(github.account, GitHubApp):
        if granted == "write":
            checklist.add(State.PASS, _ISSUE_WRITES_CHECK, "the App may write issues")
        else:
            checklist.add(
                State.FAIL,
                _ISSUE_WRITES_CHECK,
                f"the App's installation grants Issues: {granted or 'no access'}; "
                "grant Issues: read and write to create issues, sub-issues, and "
                "blocked-by links.",
            )
    elif roles & _LINKING_ROLES:
        held = ", ".join(sorted(roles & _LINKING_ROLES))
        checklist.add(State.PASS, _ISSUE_WRITES_CHECK, f"the token's user has {held}")
    elif roles:
        checklist.add(
            State.FAIL,
            _ISSUE_WRITES_CHECK,
            f"the token's user has only {', '.join(sorted(roles))} access to "
            f"{slug}; give it at least the triage role to add sub-issues and "
            "blocked-by links.",
        )
    else:
        checklist.add(
            State.NOT_VERIFIED,
            _ISSUE_WRITES_CHECK,
            "GitHub did not show the token's role; it needs Issues read and "
            "write, and at least the triage role.",
        )


_FOLDERS_CHECK = "toolchain folders"
_LANGUAGES_CHECK = "languages have toolchains"
_FOLDER_CHECK_NAMES = (_FOLDERS_CHECK, _LANGUAGES_CHECK)
_IMAGES_CHECK = "toolchain images"


def _folder_checks(
    checklist: Checklist, github: GitHub, slug: str, branch: str
) -> dict[str, str] | None:
    """Report the toolchain of each folder other than the root, from the branch.

    Returns them by folder, or None when the branch's files cannot be listed.
    """
    try:
        paths = github.tree(slug, branch)
    except GitError as error:
        checklist.add(
            State.FAIL,
            _FOLDERS_CHECK,
            f"{error}. Grant contents read access on this repository.",
        )
        checklist.add(
            State.NOT_VERIFIED, _LANGUAGES_CHECK, "the branch's files are unknown"
        )
        return None
    section = settings.repositories().get(slug, RepositorySettings())
    folders = subfolders(paths, section.folders)
    detail = ", ".join(f"{folder}/ ({name})" for folder, name in folders.items())
    checklist.add(State.PASS, _FOLDERS_CHECK, detail or "none outside the root")
    return folders


def _images_check(
    checklist: Checklist,
    github: GitHub,
    slug: str,
    branch: str,
    kinds: dict[str, str | None],
) -> None:
    """Name the image each folder's toolchain resolves to on the branch.

    `kinds` maps each folder, the root as `.`, to its toolchain kind, or None.
    """
    found = {folder: name for folder, name in kinds.items() if name is not None}
    if not found:
        return
    section = settings.repositories().get(slug, RepositorySettings())

    def describe() -> str:
        return "; ".join(
            f"{'root' if folder == ROOT else f'{folder}/'} ({name}): "
            f"{_folder_image(github, slug, branch, folder, name, section)}"
            for folder, name in found.items()
        )

    checklist.run(
        _IMAGES_CHECK,
        describe,
        "Set default_version or a tag in the named table, and grant contents "
        "read access.",
    )


def _folder_image(
    github: GitHub,
    slug: str,
    branch: str,
    folder: str,
    name: str,
    section: RepositorySettings,
) -> str:
    """Return the image one folder's toolchain runs in, from the branch's files."""
    if name == CUSTOM:
        if section.image is None:
            raise ToolchainError(f'[repositories."{slug}"] sets no image.')
        return custom_image(slug, section.image)
    override = section.image if folder == ROOT else None
    return toolchain_image(
        name, _branch_reader(github, slug, branch, folder), slug, override
    )


def _branch_reader(github: GitHub, slug: str, branch: str, folder: str) -> Reader:
    """Return a reader of one folder's files on a branch, on GitHub."""

    def read(name: str) -> str | None:
        path = name if folder == ROOT else f"{folder}/{name}"
        try:
            return github.contents(slug, path, branch).decode("utf-8", "replace")
        except NotFoundError:
            return None

    return read


def _languages_check(
    checklist: Checklist, github: GitHub, slug: str, kinds: set[str]
) -> None:
    """Warn about a language GitHub counts that none of the toolchains runs."""
    try:
        languages = github.languages(slug)
    except GitError as error:
        checklist.add(State.NOT_VERIFIED, _LANGUAGES_CHECK, str(error))
        return
    missing = uncovered(languages, kinds)
    if missing:
        checklist.add(State.WARN, _LANGUAGES_CHECK, uncovered_warning(slug, missing))
        return
    checklist.add(
        State.PASS, _LANGUAGES_CHECK, f"{', '.join(languages) or 'none'} counted"
    )


# The lock files that name a repository's toolchain, and the checks of theirs.
_PYTHON_LOCK = "uv.lock"
_GO_LOCK = "go.sum"
_GO_MODULE = "go.mod"
_TOOLCHAIN_CHECK = "toolchain detected"
_TEST_SCRIPT_CHECK = f"{NODE_PACKAGE} has a test script"


def _present_check(name: str) -> str:
    """Return the name of the check that says a base-branch file is there."""
    return f"{name} present"


_PYTHON_LOCK_PRESENT = _present_check(_PYTHON_LOCK)
_PYTEST_CHECK = f"{_PYTHON_LOCK} includes pytest"
_GO_LOCK_PRESENT = _present_check(_GO_LOCK)
_NODE_LOCK_PRESENT = _present_check(NODE_LOCK)
_RUST_LOCK_PRESENT = _present_check(RUST_LOCK)
_LOCK_CHECK_NAMES = (
    _PYTHON_LOCK_PRESENT,
    _PYTEST_CHECK,
    _GO_LOCK_PRESENT,
    _RUST_LOCK_PRESENT,
    _NODE_LOCK_PRESENT,
    _TEST_SCRIPT_CHECK,
)


@dataclass(frozen=True)
class _BaseFile:
    """A base-branch file: its contents, or that it could not be read."""

    content: bytes | None = None
    unreadable: bool = False

    @property
    def found(self) -> bool:
        """Whether the file is there, or failed to read: either ends the search."""
        return self.unreadable or self.content is not None


def _lock_checks(
    checklist: Checklist,
    github: GitHub,
    slug: str,
    branch: str,
    folders: dict[str, str],
) -> str | None:
    """Check the lock file of the toolchain the base branch's root files name.

    `uv.lock` means Python and must include pytest; `go.sum` means Go and must
    be readable, though a Go module without dependencies has only its `go.mod`;
    `Cargo.lock` means Rust, and a `Cargo.toml` without it fails;
    `package-lock.json` means Node, whose package.json must define the test
    script `npm test` runs unless another folder's toolchain has tests. With
    none of them, the repository's section must name its commands, or
    `folders` hold a toolchain. Returns the root's toolchain kind, if any.
    """
    uv_lock = _base_file(checklist, github, slug, _PYTHON_LOCK, branch)
    if uv_lock.found:
        if uv_lock.content is not None:
            lock = uv_lock.content
            checklist.run(
                _PYTEST_CHECK,
                lambda: _pytest_locked(lock),
                "Add pytest to the uv environment and commit the regenerated uv.lock.",
            )
        return PYTHON
    for name in (_GO_LOCK, _GO_MODULE):
        if _base_file(checklist, github, slug, name, branch).found:
            return GO
    if _base_file(checklist, github, slug, RUST_LOCK, branch).found:
        return RUST
    section = settings.repositories().get(slug, RepositorySettings())
    node_lock = _base_file(checklist, github, slug, NODE_LOCK, branch)
    if node_lock.found:
        # Another folder's tests, such as a Python root's, spare it a test script.
        if node_lock.content is not None and section.test is None and not folders:
            checklist.run(
                _TEST_SCRIPT_CHECK,
                lambda: _test_script(github, slug, branch),
                f"Add scripts.test to {NODE_PACKAGE} for npm test to run, or set "
                f'test in [repositories."{slug}"].',
            )
        return NODE
    if names_commands(section):
        checklist.add(State.PASS, _TOOLCHAIN_CHECK, f'named in [repositories."{slug}"]')
        return CUSTOM
    if _base_file(checklist, github, slug, RUST_MANIFEST, branch).found:
        checklist.add(
            State.FAIL,
            _TOOLCHAIN_CHECK,
            undetected(slug, has_package=False, has_crate=True),
        )
        return None
    if folders:
        listed = ", ".join(f"{folder}/" for folder in folders)
        checklist.add(State.PASS, _TOOLCHAIN_CHECK, f"none at the root; in {listed}")
        return None
    has_package = _base_file(checklist, github, slug, NODE_PACKAGE, branch).found
    checklist.add(
        State.FAIL, _TOOLCHAIN_CHECK, undetected(slug, has_package=has_package)
    )
    return None


def _test_script(github: GitHub, slug: str, branch: str) -> str:
    """Report the test script of the base branch's package.json, or raise."""
    scripts = package_scripts(github.contents(slug, NODE_PACKAGE, branch).decode())
    if not scripts.get("test"):
        raise ValueError(f"{NODE_PACKAGE} defines no scripts.test")
    return f"{NODE_PACKAGE} defines scripts.test: {scripts['test']}"


def _base_file(
    checklist: Checklist, github: GitHub, slug: str, name: str, branch: str
) -> _BaseFile:
    """Read one file of the base branch, reporting it when it is there or fails.

    An absent file is reported nowhere, so a Go repository's missing `uv.lock`
    is not a failure.
    """
    try:
        content = github.contents(slug, name, branch)
    except NotFoundError:
        return _BaseFile()
    except GitError as error:
        checklist.add(
            State.FAIL,
            _present_check(name),
            f"{str(error).rstrip('.')}. Commit {name} to the base branch and "
            "grant contents read access.",
        )
        return _BaseFile(unreadable=True)
    checklist.add(
        State.PASS, _present_check(name), f"read and decoded {name} from {branch}"
    )
    return _BaseFile(content=content)


def _repository_check_names(
    reference: IssueReference | RepositoryReference,
) -> tuple[str, ...]:
    issue = (
        ("issue read", "issue comments read")
        if isinstance(reference, IssueReference)
        else ()
    )
    base = ("base branch present",) if settings.base_branch() else ()
    return (
        *issue,
        "repository clone access",
        _SETTINGS_CHECK,
        *base,
        "pull requests read",
        _ISSUE_WRITES_CHECK,
        "check runs read",
        *_LOCK_CHECK_NAMES,
        *_FOLDER_CHECK_NAMES,
        _IMAGES_CHECK,
    )


def _pytest_locked(lock: bytes) -> str:
    try:
        parsed = tomllib.loads(lock.decode("utf-8"))
    except (UnicodeDecodeError, tomllib.TOMLDecodeError) as error:
        raise ValueError(f"uv.lock is not readable TOML: {error}") from error
    packages = parsed.get("package")
    if not isinstance(packages, list) or not any(
        isinstance(package, dict) and package.get("name") == "pytest"
        for package in packages
    ):
        raise ValueError("uv.lock contains no package named pytest")
    return "uv.lock is valid TOML and contains pytest"
