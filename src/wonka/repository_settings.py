"""A step's `.wonka.yaml`: read from the default branch, applied, and logged.

The file is read from the root of the default branch's commit as the step
fetched it, never from the clone's files, an issue branch, or a pull request,
so a pull request cannot change the settings that merge it. A link or a file
over `MAX_BYTES` is refused unread. A file that fails validation is not
applied at all: the step runs with the operator's settings, and the error is
commented once on the issue or pull request until the file changes.
"""

from __future__ import annotations

import hashlib
import logging
import os
import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass

from wonka import settings
from wonka.config import ROLES, Config, GitHubSettings, RepositoryFile, SettingSource
from wonka.git import GitError, GitHub, Repository
from wonka.git.committed import CommittedFile
from wonka.repository_config import (
    FILE_NAMES,
    KEYS,
    MAX_BYTES,
    RepositoryFileError,
    parse_file,
    quoted,
)
from wonka.toolchain import Toolchain
from wonka.workspace.log import LogFields, SettingRecord, SettingsRecord

_LINK_MODE = "120000"
_BACKTICKS = re.compile(r"`+")
logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class Loaded:
    """What a step found on the default branch.

    `file` is the validated file the step applies, or None when there is none
    or it failed; `name` and `blob` say which file was read. `problems` are
    the validation errors, each naming the file, key path, and reason, and
    `ignored` names a second file that is not read.
    """

    file: RepositoryFile | None = None
    name: str | None = None
    blob: str | None = None
    problems: tuple[str, ...] = ()
    ignored: str | None = None

    @property
    def notes(self) -> tuple[str, ...]:
        """What else the issue's log and `wonka doctor` say about the file."""
        if self.ignored is None:
            return ()
        return (f"{self.ignored} was ignored: {self.name} is there too.",)


def load(repository: Repository, slug: str, config: Config) -> Loaded:
    """Read and validate the file at the root of the fetched default branch."""
    found: list[CommittedFile] = []
    for name in FILE_NAMES:
        try:
            entry = repository.default_branch_file(name, MAX_BYTES)
        except UnicodeDecodeError:
            return Loaded(name=name, problems=(f"{name}: is not UTF-8 text",))
        if entry is not None:
            found.append(entry)
    if not found:
        return Loaded()
    chosen = found[0]
    return _validated(
        chosen.name,
        chosen.blob,
        chosen.text,
        _refusal(chosen.mode, chosen.size),
        _ignored([entry.name for entry in found]),
        config,
        lambda branch: repository.branch_exists(branch),
        slug,
    )


def load_remote(github: GitHub, slug: str, branch: str, config: Config) -> Loaded:
    """Read and validate the file at the root of a branch, through GitHub's API.

    `wonka doctor` uses it, which has no clone.
    """
    entries = github.root_entries(slug, branch)
    found = [name for name in FILE_NAMES if name in entries]
    if not found:
        return Loaded()
    name = found[0]
    mode, blob, size = entries[name]
    refusal = _refusal(mode, size)
    text = None
    if refusal is None:
        try:
            text = github.blob(slug, blob).decode("utf-8")
        except UnicodeDecodeError:
            refusal = "is not UTF-8 text"
    return _validated(
        name,
        blob,
        text,
        refusal,
        _ignored(found),
        config,
        lambda wanted: _has_branch(github, slug, wanted),
        slug,
    )


def _has_branch(github: GitHub, slug: str, branch: str) -> bool:
    try:
        github.latest_commit(slug, branch)
    except GitError:
        return False
    return True


def _refusal(mode: str, size: int) -> str | None:
    """Say why a file is not read, or None when it may be."""
    if mode == _LINK_MODE:
        return "is a symbolic link, which Wonka never follows"
    if not mode.startswith("100"):
        return "is not a file"
    if size > MAX_BYTES:
        return f"is {size:,} bytes, more than the {MAX_BYTES:,} Wonka reads"
    return None


def _ignored(names: Sequence[str]) -> str | None:
    return names[1] if len(names) > 1 else None


def _validated(
    name: str,
    blob: str,
    text: str | None,
    refusal: str | None,
    ignored: str | None,
    config: Config,
    has_branch: Callable[[str], bool],
    slug: str,
) -> Loaded:
    if refusal is not None or text is None:
        problem = f"{name}: {refusal or 'could not be read'}"
        return Loaded(name=name, blob=blob, problems=(problem,), ignored=ignored)
    try:
        file = parse_file(name, blob, text, config)
    except RepositoryFileError as error:
        problems = tuple(f"{name}: {problem}" for problem in error.problems)
        return Loaded(name=name, blob=blob, problems=problems, ignored=ignored)
    if file.base_branch and not has_branch(file.base_branch):
        problem = (
            f"{name}: pull_requests.base_branch: {slug} has no branch "
            f"{quoted(file.base_branch)}"
        )
        return Loaded(name=name, blob=blob, problems=(problem,), ignored=ignored)
    return Loaded(file=file, name=name, blob=blob, ignored=ignored)


def configure(repository: Repository, slug: str) -> Loaded:
    """Apply the fetched default branch's file to the rest of the step.

    The caller fetched the repository and holds `settings.repository_scope`.
    The clone's base branch becomes the one the settings now name.
    """
    loaded = load(repository, slug, settings.config())
    settings.use_repository(loaded.file)
    repository.base = settings.base_branch()
    if loaded.ignored:
        logger.warning(
            "Ignored the settings file %s because %s is there too",
            loaded.ignored,
            loaded.name,
        )
    if loaded.problems:
        logger.warning(
            "Ignored the settings file %s and kept the operator's settings:\n%s",
            loaded.name,
            "\n".join(loaded.problems),
        )
    return loaded


# Each key of the file and the field of `[github]` that holds the operator's value.
_GITHUB_FIELDS = {
    f"{section}.{key}": key for section, keys in KEYS.items() for key in keys
}
# The getter that returns the value a step uses for each field of the file.
_GETTERS: dict[str, Callable[[], object]] = {
    "draft": settings.draft_mode,
    "squash": settings.squash_on_ready,
    "branch_update": settings.branch_update,
    "base_branch": settings.base_branch,
    "resolve_threads": settings.resolve_threads,
    "auto_merge": settings.auto_merge,
    "skip_checks": settings.skipped_checks,
}


def resolved(loaded: Loaded) -> dict[str, SettingRecord]:
    """Return each setting the file may change, as the step uses it, and its source.

    The source is `repository` when the file's value applies, `config` when
    the operator's config sets it, and `default` otherwise. An `auto_merge`
    above the operator's is capped at it, so the operator's value applies.
    """
    config = settings.config()
    github = config.github
    file = loaded.file
    values: dict[str, SettingRecord] = {}
    for path, field in _GITHUB_FIELDS.items():
        operator = _operator_source(github, field)
        given = getattr(file, field) if file else None
        used = _GETTERS[field]()
        source = "repository" if given is not None and given == used else operator
        value = list(used) if isinstance(used, tuple) else used
        values[path] = {"value": value, "source": source}
    models = settings.model_settings()
    for role in ROLES:
        if file and role in file.roles and file.roles[role] in config.profiles:
            source: SettingSource = "repository"
        # `WONKA_MODEL` names the model of the roles the config leaves out.
        elif (
            role in config.roles
            or "default" in config.roles
            or os.getenv("WONKA_MODEL")
        ):
            source = "config"
        else:
            source = "default"
        values[f"roles.{role}"] = {"value": models[role].profile, "source": source}
    return values


def _operator_source(github: GitHubSettings, field: str) -> SettingSource:
    return "config" if field in github.given else "default"


def record(
    log: LogFields, loaded: Loaded, toolchains: Sequence[Toolchain] = ()
) -> None:
    """Keep in the log the settings this step uses, where each came from, and
    the image each toolchain runs in. The caller saves the log."""
    entry: SettingsRecord = {"file": loaded.name, "values": resolved(loaded)}
    if loaded.blob:
        entry["blob"] = loaded.blob
    if loaded.notes:
        entry["notes"] = list(loaded.notes)
    if loaded.problems:
        entry["errors"] = list(loaded.problems)
    if toolchains:
        entry["toolchains"] = [
            {
                "folder": toolchain.folder,
                "toolchain": toolchain.name,
                "image": toolchain.image,
                "source": toolchain.image_source,
            }
            for toolchain in toolchains
        ]
    log["settings"] = entry


def report(
    github: GitHub, log: LogFields, loaded: Loaded, slug: str, number: int
) -> None:
    """Comment the file's validation errors on an issue or pull request, once.

    The comment is made again only once the file on the default branch
    changes. One that fails is tried again by the next step. The caller saves
    the log.
    """
    if not loaded.problems:
        return
    key = loaded.blob or hashlib.sha256("\n".join(loaded.problems).encode()).hexdigest()
    if log.get("repository_file_reported") == key:
        return
    try:
        github.add_comment(slug, number, comment(loaded))
    except GitError as error:
        logger.warning(
            "Could not comment on the errors of the settings file %s: %s",
            loaded.name,
            error,
        )
        return
    log["repository_file_reported"] = key


def comment(loaded: Loaded) -> str:
    """Write the comment that explains why the repository's file is not used."""
    problems = "\n".join(loaded.problems)
    longest = max((len(run) for run in _BACKTICKS.findall(problems)), default=0)
    fence = "`" * max(3, longest + 1)
    return (
        f"Wonka could not use `{loaded.name}` from the default branch, so it "
        "works here with the operator's settings alone. Fix the file on the "
        "default branch to apply it:\n\n"
        f"{fence}text\n{problems}\n{fence}"
    )


def describe(loaded: Loaded) -> str:
    """Say in one line what the file resolves to, for `wonka doctor`."""
    values = resolved(loaded)
    listed = "; ".join(
        f"{path} = {_shown(entry['value'])} ({entry['source']})"
        for path, entry in values.items()
    )
    found = f"{loaded.name} " if loaded.name else "no .wonka.yaml; "
    notes = " ".join(loaded.notes)
    return f"{found}{notes + ' ' if notes else ''}{listed}"


def _shown(value: object) -> str:
    if isinstance(value, list):
        return "[" + ", ".join(str(item) for item in value) + "]"
    if isinstance(value, bool):
        return str(value).lower()
    return "none" if value is None else str(value)
