"""Packaged Wonka prompts, the user's overrides of them, and fenced input."""

from __future__ import annotations

import re
from collections.abc import Iterable, Sequence
from importlib.resources import files
from typing import Literal, get_args

from wonka.git import Terms
from wonka.settings import prompts_root
from wonka.toolchain import Toolchain

SECURITY = "security.md"
Tag = Literal[
    "issue_title",
    "issue_body",
    "comment",
    "plan",
    "report",
    "audit_log",
    "earlier_verdicts",
    "ci_check",
    "diff",
    "changed_files",
    "template",
    "lessons",
    "guidelines",
    "skills",
    "conflicts",
    "transcript",
    "failure",
]
# Any opening or closing tag of ours inside untrusted text, so it can neither
# end its own fence nor forge another one.
_OWN_TAG = re.compile(rf"<(?=/?(?:{'|'.join(get_args(Tag))})\b)", re.IGNORECASE)


def _read(name: str) -> str:
    override = prompts_root() / name
    if override.is_file():
        return override.read_text(encoding="utf-8")
    return files(__name__).joinpath(name).read_text(encoding="utf-8")


_TEST_PLACEHOLDER = "{test}"
_LINT_PLACEHOLDER = "{lint}"
# Where a toolchain has no lint command, the prompt says so instead.
_NO_LINT = "no lint command"
_TYPECHECK_PLACEHOLDER = "{typecheck}"
_NO_TYPECHECK = "no type check command"
_PULL_REQUEST_PLACEHOLDER = "{pull_request}"
_FORGE_PLACEHOLDER = "{forge}"


def load(
    name: str, toolchains: Sequence[Toolchain] = (), terms: Terms | None = None
) -> str:
    """Return a prompt by file name, after the security rules every agent follows.

    The prompt is read from the user's prompts folder when it has one, never
    from a clone. The security rules are always the packaged ones.
    `terms` fill the prompt's `{pull_request}` and `{forge}` tokens with the
    forge's own words for them, and `toolchains` its `{test}`, `{lint}` and
    `{typecheck}` tokens with their commands, leaving every other brace as it is.
    """
    vocabulary = terms or Terms()
    security = _with_terms(
        files(__name__).joinpath(SECURITY).read_text(encoding="utf-8"), vocabulary
    )
    prompt = _with_terms(_read(name), vocabulary)
    if toolchains:
        prompt = _with_toolchains(prompt, toolchains)
    return f"{security}\n\n{prompt}"


def _with_terms(prompt: str, terms: Terms) -> str:
    """Put the forge's words for itself and its pull requests in the prompt."""
    return prompt.replace(_PULL_REQUEST_PLACEHOLDER, terms.pull_request).replace(
        _FORGE_PLACEHOLDER, terms.host
    )


def _with_toolchains(prompt: str, toolchains: Sequence[Toolchain]) -> str:
    """Put each toolchain's test, lint and type check commands in the prompt.

    A command outside the root names its folder, such as `npm test` in web/.
    """
    tests = [
        f"`{toolchain.test}`{toolchain.place}"
        for toolchain in toolchains
        if toolchain.test is not None
    ]
    lints = [
        " and ".join(f"`{command}`" for command in toolchain.lint) + toolchain.place
        for toolchain in toolchains
        if toolchain.lint
    ]
    typechecks = [
        f"`{toolchain.typecheck}`{toolchain.place}"
        for toolchain in toolchains
        if toolchain.typecheck is not None
    ]
    return (
        prompt.replace(_TEST_PLACEHOLDER, ", ".join(tests))
        .replace(_LINT_PLACEHOLDER, ", ".join(lints) or _NO_LINT)
        .replace(_TYPECHECK_PLACEHOLDER, ", ".join(typechecks) or _NO_TYPECHECK)
    )


def fence(tag: Tag, text: str, **attributes: str | int) -> str:
    """Wrap untrusted text in one of Wonka's tags.

    Tags of Wonka's own inside the text are escaped, so the text cannot close
    its fence or pose as a part of the request Wonka wrote.
    """
    rendered = "".join(
        f' {name}="{_attribute(str(value))}"' for name, value in attributes.items()
    )
    return f"<{tag}{rendered}>\n{_OWN_TAG.sub('&lt;', text)}\n</{tag}>"


def join(sections: Iterable[str]) -> str:
    """Join the sections of a request, leaving out the empty ones."""
    return "\n\n".join(section for section in sections if section)


def file_list(names: Sequence[str]) -> str:
    """Fence file names as a bulleted list."""
    return fence("changed_files", "\n".join(f"- {name}" for name in names))


def submodules(paths: Sequence[str]) -> str:
    """Say which paths are submodules, or nothing without any."""
    if not paths:
        return ""
    return (
        "These paths are git submodules, other repositories the code uses. They "
        "are read-only and their content is not checked out, so their folders "
        "are empty here and the file list leaves them out:\n" + file_list(paths)
    )


def _attribute(value: str) -> str:
    return value.replace("&", "&amp;").replace('"', "&quot;").replace("<", "&lt;")
