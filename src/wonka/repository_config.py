"""The settings a target repository gives Wonka in its `.wonka.yaml`, version 1.

The file is untrusted input from the repository, like its guidelines. It may
set only how Wonka treats the repository's code, and lower or pick among
what the operator's config allows; every key the operator alone sets is an
error. `KEYS`, `ROLE` and `IMAGE` define each key once, for the validator
here and for the JSON Schema `wonka.repository_schema` writes.
"""

from __future__ import annotations

import re
import reprlib
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Literal, cast, get_args

import yaml
from yaml.nodes import Node

from wonka.config import (
    ROLES,
    YOLO,
    AutoMerge,
    Config,
    DraftMode,
    RepositoryFile,
    ResolveThreads,
)
from wonka.git import UpdateMethod
from wonka.settings import is_allowed_image
from wonka.toolchain import VERSION as VERSION_FIELD

# The names Wonka looks for at the root of the default branch; the first wins.
FILE_NAMES = (".wonka.yaml", ".wonka.yml")
# The most bytes of the file Wonka reads; a larger one is refused unread.
MAX_BYTES = 64 * 1024
# The most problems an error lists, and the most of each it shows, so that its
# message stays below MAX_MESSAGE_CHARS and fits one GitHub comment.
MAX_PROBLEMS = 20
MAX_PROBLEM_CHARS = 1500
MAX_MESSAGE_CHARS = 32 * 1024
# The most of one value or key a problem quotes, and of a parser's reason.
MAX_QUOTED_CHARS = 200
MAX_REASON_CHARS = 500
# How much of a list or mapping a problem quotes.
_QUOTED_ITEMS = 20
_QUOTED_LEVELS = 3
_CUT = "..."
VERSION = 1
Kind = Literal["boolean", "string", "choice", "strings"]


@dataclass(frozen=True)
class Key:
    """One setting of the file: the values it takes, and what it means.

    `pattern` is a regular expression a string must match whole, written so
    Python and JSON Schema read it alike.
    """

    kind: Kind
    description: str
    choices: tuple[str, ...] = ()
    pattern: str | None = None


_BRANCH = r"(?!.*\.\.)[A-Za-z0-9_][A-Za-z0-9._/-]*"
_IMAGE = r"[A-Za-z0-9](?:[A-Za-z0-9._/:@-]|\{version\})*"
# The repository owns these: its value replaces the operator's. `auto_merge`
# is the exception, capped at the operator's value.
KEYS: Mapping[str, Mapping[str, Key]] = {
    "pull_requests": {
        "draft": Key(
            "choice",
            "When Wonka's pull requests are drafts: until their checks pass, "
            "always, or never.",
            get_args(DraftMode),
        ),
        "squash": Key(
            "boolean",
            "Whether Wonka folds its commits into one when it marks a draft ready.",
        ),
        "branch_update": Key(
            "choice",
            "How a branch behind its base branch catches up with it.",
            get_args(UpdateMethod),
        ),
        "base_branch": Key(
            "string",
            "The branch work starts from and pull requests target, instead of "
            "the default branch.",
            pattern=_BRANCH,
        ),
        "resolve_threads": Key(
            "choice",
            "Whose review threads Wonka resolves once it changed code for them.",
            get_args(ResolveThreads),
        ),
    },
    "merging": {
        "auto_merge": Key(
            "choice",
            "The largest measured size of pull request Wonka merges itself, or "
            "never; capped at the operator's value.",
            tuple(value for value in get_args(AutoMerge) if value != YOLO),
        ),
        "skip_checks": Key(
            "strings",
            "The CI checks Wonka ignores, each name may use `*` wildcards; "
            "replaces the operator's list.",
        ),
    },
}
ROLE = Key(
    "string", "The name of a profile the operator's config defines, for this role."
)
IMAGE = Key(
    "string",
    "The image this toolchain runs in, `{version}` standing for the version "
    "the folder declares; it must match one of the operator's allowed_images.",
    pattern=_IMAGE,
)
# Keys of the operator's config a repository can never set, wherever they
# appear in the file: they spend the operator's money or time, decide whom
# Wonka trusts, or name the operator's paths and credentials.
OPERATOR_KEYS = frozenset(
    {
        "new_packages",
        "agent_timeout_seconds",
        "allowed_images",
        "api_key",
        "api_key_env",
        "app_id",
        "app_key_file",
        "apply",
        "base_url",
        "branch_prefix",
        "budget",
        "code_repositories",
        "command_timeout_seconds",
        "commit_email_domain",
        "default",
        "default_version",
        "dependencies",
        "folders",
        "github",
        "install",
        "label",
        "lint",
        "max_agent_steps",
        "max_bot_runs",
        "max_open_pull_requests",
        "max_opened_issues",
        "max_rounds",
        "max_tokens_per_repository_per_day",
        "min_age_days",
        "model",
        "org",
        "paths",
        "profiles",
        "prompts",
        "provider",
        "providers",
        "refuse_severity",
        "repositories",
        "serve",
        "status_label_prefix",
        "test",
        "timeout_seconds",
        "trusted_associations",
        "trusted_logins",
        "url",
        "work_filed_bugs",
        "workspace",
        "yolo",
    }
)


class RepositoryFileError(ValueError):
    """The repository's file cannot be used; `problems` name each key and why.

    Problems past `MAX_PROBLEMS` are only counted, in a last entry.
    """

    def __init__(self, name: str, problems: list[str]) -> None:
        listed = [_cut(problem, MAX_PROBLEM_CHARS) for problem in problems]
        if len(listed) > MAX_PROBLEMS:
            more = len(listed) - MAX_PROBLEMS
            listed = [*listed[:MAX_PROBLEMS], f"and {more} more"]
        self.problems = tuple(listed)
        super().__init__("\n".join(f"{name}: {problem}" for problem in listed))


def _cut(text: str, limit: int) -> str:
    """Return the text, its middle left out when it is longer than the limit."""
    if len(text) <= limit:
        return text
    kept = limit - len(_CUT)
    tail = kept // 2
    return f"{text[: kept - tail]}{_CUT}{text[-tail:]}"


class _Quote(reprlib.Repr):
    """A `repr` that stops early, so a nested value is never written out whole."""

    def __init__(self) -> None:
        super().__init__()
        self.maxlevel = _QUOTED_LEVELS
        self.maxlist = self.maxdict = self.maxset = _QUOTED_ITEMS
        self.maxstring = self.maxlong = self.maxother = MAX_QUOTED_CHARS

    def repr_int(self, x: int, level: int) -> str:
        try:
            return _cut(repr(x), self.maxlong)
        except ValueError:  # Python refuses to print one of thousands of digits.
            return f"an integer of {x.bit_length()} bits"


_QUOTE = _Quote()


def quoted(value: object) -> str:
    """Return a value from the file as a message shows it: its `repr`, cut."""
    return _cut(_QUOTE.repr(value), MAX_QUOTED_CHARS)


def _key_name(key: object) -> str:
    """Return a key from the file as a message's key path shows it, cut."""
    if isinstance(key, int):
        return quoted(key)
    return _cut(str(key), MAX_QUOTED_CHARS)


class _AnchorError(ValueError):
    """The file holds an anchor or an alias, which Wonka refuses."""


class _Loader(yaml.SafeLoader):
    """The safe loader, without the anchors and aliases that expand a file."""

    def compose_node(self, parent: Node | None, index: int) -> Node | None:
        event = self.peek_event()
        if event.anchor is not None:
            kind = "an alias" if isinstance(event, yaml.AliasEvent) else "an anchor"
            raise _AnchorError(
                f"line {event.start_mark.line + 1} has {kind}, which "
                "Wonka does not allow; write the value out"
            )
        return super().compose_node(parent, index)


# What the safe loader raises, besides its own errors, for a scalar it cannot
# build: a date that does not exist, or `!!bool maybe`.
_SCALAR_ERRORS = (ValueError, OverflowError, LookupError, AttributeError)


def parse_file(name: str, blob: str, text: str, config: Config) -> RepositoryFile:
    """Validate a repository's file against the operator's config.

    Raises `RepositoryFileError` listing every problem, each naming its key
    path, so the file applies whole or not at all.
    """
    try:
        # The loader is a safe one, which the lint rule cannot tell.
        data = yaml.load(text, Loader=_Loader)  # noqa: S506
    except _AnchorError as error:
        raise RepositoryFileError(name, [str(error)]) from None
    except (yaml.YAMLError, *_SCALAR_ERRORS) as error:
        reason = _cut(" ".join(str(error).split()), MAX_REASON_CHARS)
        raise RepositoryFileError(name, [f"is not valid YAML: {reason}"]) from None
    validator = _Validator(config)
    values = validator.document(data)
    if validator.problems:
        raise RepositoryFileError(name, validator.problems)
    return RepositoryFile(
        name=name,
        blob=blob,
        draft=cast("DraftMode | None", values.get("draft")),
        squash=cast("bool | None", values.get("squash")),
        branch_update=cast("UpdateMethod | None", values.get("branch_update")),
        base_branch=cast("str | None", values.get("base_branch")),
        resolve_threads=cast("ResolveThreads | None", values.get("resolve_threads")),
        auto_merge=cast("AutoMerge | None", values.get("auto_merge")),
        skip_checks=cast("tuple[str, ...] | None", values.get("skip_checks")),
        roles=cast("dict[str, str]", values.get("roles", {})),
        images=cast("dict[str, str]", values.get("images", {})),
    )


@dataclass
class _Validator:
    config: Config

    def __post_init__(self) -> None:
        self.problems: list[str] = []

    def fail(self, path: str, reason: str) -> None:
        self.problems.append(f"{path}: {reason}")

    def document(self, data: object) -> dict[str, object]:
        if not isinstance(data, dict):
            self.fail(
                "(top level)", f"must be a mapping that starts with version: {VERSION}"
            )
            return {}
        version = data.get("version")
        if "version" not in data:
            self.fail("version", f"is required; set it to {VERSION}")
        elif type(version) is not int or version != VERSION:
            self.fail("version", f"must be {VERSION}, not {quoted(version)}")
        values: dict[str, object] = {}
        for key, value in data.items():
            if key == "version":
                continue
            if key in KEYS:
                values |= self.section(str(key), value, KEYS[key])
            elif key == "roles":
                values["roles"] = self.roles(value)
            elif key == "toolchains":
                values["images"] = self.toolchains(value)
            else:
                self.unknown(_key_name(key), key, [*KEYS, "roles", "toolchains"])
        return values

    def unknown(self, path: str, key: object, known: list[str]) -> None:
        if key in OPERATOR_KEYS:
            self.fail(
                path,
                "is the operator's to set, in Wonka's own config, never in the "
                "repository",
            )
        else:
            self.fail(path, f"is not a key here; use one of {', '.join(known)}")

    def mapping(self, path: str, value: object) -> dict[object, object]:
        if isinstance(value, dict):
            return value
        self.fail(path, "must be a mapping")
        return {}

    def section(
        self, where: str, value: object, keys: Mapping[str, Key]
    ) -> dict[str, object]:
        values = {}
        for key, given in self.mapping(where, value).items():
            path = f"{where}.{_key_name(key)}"
            if key in keys:
                values[str(key)] = self.value(path, keys[str(key)], given)
            else:
                self.unknown(path, key, list(keys))
        return values

    def value(self, path: str, key: Key, given: object) -> object:
        if key.kind == "boolean" and not isinstance(given, bool):
            self.fail(path, f"must be true or false, not {quoted(given)}")
        elif key.kind == "choice" and given not in key.choices:
            if given == YOLO:
                self.fail(
                    path,
                    "yolo is the operator's alone; use one of "
                    f"{', '.join(key.choices)}",
                )
            else:
                self.fail(
                    path,
                    f"must be one of {', '.join(key.choices)}, not {quoted(given)}",
                )
        elif key.kind == "string":
            return self.string(path, key, given)
        elif key.kind == "strings":
            if not isinstance(given, list) or not all(
                isinstance(item, str) and item for item in given
            ):
                self.fail(path, "must be a list of non-empty strings")
                return None
            return tuple(given)
        return given

    def string(self, path: str, key: Key, given: object) -> str | None:
        if not isinstance(given, str) or not given:
            self.fail(path, f"must be a non-empty string, not {quoted(given)}")
            return None
        if key.pattern and not re.fullmatch(key.pattern, given):
            self.fail(path, f"{quoted(given)} is not a valid value here")
            return None
        return given

    def roles(self, value: object) -> dict[str, str]:
        roles = {}
        profiles = sorted(self.config.profiles)
        for role, given in self.mapping("roles", value).items():
            path = f"roles.{_key_name(role)}"
            if role not in ROLES:
                self.unknown(path, role, list(ROLES))
                continue
            name = self.string(path, ROLE, given)
            if name is None:
                continue
            if name not in self.config.profiles:
                defined = (
                    f"use one of {', '.join(profiles)}"
                    if profiles
                    else "it defines none"
                )
                self.fail(
                    path,
                    f"profile {quoted(name)} is not one the operator's config "
                    f"defines; {defined}",
                )
                continue
            roles[str(role)] = name
        return roles

    def toolchains(self, value: object) -> dict[str, str]:
        images = {}
        for name, table in self.mapping("toolchains", value).items():
            where = f"toolchains.{_key_name(name)}"
            if name not in self.config.toolchains:
                self.unknown(where, name, list(self.config.toolchains))
                continue
            for key, given in self.mapping(where, table).items():
                if key != "image":
                    self.unknown(f"{where}.{_key_name(key)}", key, ["image"])
                    continue
                image = self.image(f"{where}.image", str(name), given)
                if image is not None:
                    images[str(name)] = image
        return images

    def image(self, path: str, name: str, given: object) -> str | None:
        """Read an image, which one of the operator's allowed_images must match.

        A `{version}` in it is checked with the toolchain's default_version
        filled in; the step checks it again with the folder's own version.
        """
        image = self.string(path, IMAGE, given)
        if image is None:
            return None
        patterns = self.config.allowed_images
        if not patterns:
            self.fail(
                path,
                f"image {quoted(image)} is refused: the operator's [toolchains] "
                "allowed_images is empty, so the repository may name no image",
            )
            return None
        version = self.config.toolchains[name].default_version
        filled = image.replace(VERSION_FIELD, version) if version else image
        if not is_allowed_image(filled, patterns):
            self.fail(
                path,
                f"image {quoted(filled)} matches none of the operator's "
                f"allowed_images: {', '.join(patterns)}",
            )
            return None
        return image
