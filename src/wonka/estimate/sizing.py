"""The size and toolchain of each open issue an estimate covers.

An issue whose plan refuses it or finds it done needs no work. An issue's
size is its stored plan's, or else a sizing-only answer of the
plan role's model: one call on the issue's text, by the planner's own size
rules, with no plan written or kept. A plan that splits its issue counts as
its pieces not yet filed as issues; each fits one pull request, so it counts
as `L`, the largest size that does.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from pathlib import PurePosixPath
from typing import Literal

from langchain_core.language_models import BaseChatModel

from wonka import prompts
from wonka.agent import complete
from wonka.git import GitError, GitHub, IssueReference, LabelledIssue
from wonka.plan import sections
from wonka.profiles import planned_profile
from wonka.store import Store
from wonka.toolchain import CUSTOM, LANGUAGES, kind, subfolders
from wonka.workspace.issue import tokens

# The size a piece of a split counts as.
PIECE_SIZE = "L"
# How an issue's size is known.
SizedBy = Literal["plan", "model", "split"]
# A sizing-only answer: the issue's size and the tokens the call used.
Sizer = Callable[[LabelledIssue], tuple[str, int]]


@dataclass(frozen=True)
class Work:
    """One pull request to estimate: an open issue, or a piece of its split.

    `key` names it in the output, such as `#12` or `#12.2` for a split's second
    piece. `blockers` are the keys of the work it waits for, and `outside` the
    open blockers the estimate does not cover, which it assumes finish first.
    """

    key: str
    reference: IssueReference
    title: str
    size: str
    sized_by: SizedBy
    toolchain: str
    blockers: tuple[str, ...] = ()
    outside: tuple[str, ...] = ()


class Toolchains:
    """The toolchain of the folders a plan names, from the repository's files.

    A repository with no toolchain files yet takes the toolchain GitHub's main
    language for it maps to, or `custom`.
    """

    def __init__(self, github: GitHub, slug: str) -> None:
        self.github = github
        self.slug = slug
        self._folders: dict[str, str] | None = None
        self._fallback: str | None = None

    def _read(self) -> dict[str, str]:
        if self._folders is None:
            try:
                paths = self.github.tree(self.slug, "HEAD")
            except GitError:
                paths = ()
            # The root is ".", which `subfolders` leaves out.
            root = kind({path for path in paths if "/" not in path})
            self._folders = {**subfolders(paths), **({".": root} if root else {})}
        return self._folders

    def _main(self) -> str:
        """The toolchain that runs most of the repository, or its main language's."""
        if self._fallback is None:
            kinds = Counter(self._read().values())
            if kinds:
                self._fallback = self._read().get(".") or kinds.most_common(1)[0][0]
            else:
                try:
                    languages = self.github.languages(self.slug)
                except GitError:
                    languages = {}
                main = max(languages, key=languages.__getitem__, default="")
                self._fallback = LANGUAGES.get(main, CUSTOM)
        return self._fallback

    def of(self, paths: Sequence[str]) -> str:
        """The toolchain most of the paths fall under, else the repository's."""
        folders = self._read()
        found = Counter(
            folders[folder]
            for path in paths
            if (folder := PurePosixPath(path).parts[0] if "/" in path else ".")
            in folders
        )
        return found.most_common(1)[0][0] if found else self._main()


def sizer(create: Callable[[], BaseChatModel]) -> Sizer:
    """Size an issue with one call of a model, by the planner's size rules.

    The model is created at the first call, so an estimate whose issues all
    have plans needs no key.
    """
    models: list[BaseChatModel] = []

    def size(issue: LabelledIssue) -> tuple[str, int]:
        if not models:
            models.append(create())
        model = models[0]
        plan_prompt = prompts.load("plan.md")
        rules = "\n".join(sections.plan_section(plan_prompt, "Category") or [])
        system = f"{prompts.load('size.md')}\n\n{sections.CATEGORY}\n{rules}"
        request = "\n\n".join(
            [
                prompts.fence("issue_title", issue.title),
                prompts.fence("issue_body", issue.body),
            ]
        )
        text, usage = complete(model=model, system_prompt=system, request=request)
        found = sections.category(text).get("size")
        if found is None:
            raise ValueError(
                f"The sizing answer for {issue.reference.slug}#"
                f"{issue.reference.number} names no size: {text.strip()[:200]!r}."
            )
        return found, tokens(usage).total()

    return size


def _pieces(issue: LabelledIssue, plan: str, toolchain: str) -> list[Work] | None:
    """The split's pieces not filed yet, each after the pieces it names, or
    None when the plan does not split its issue."""
    pieces = sections.pieces(plan)
    if not pieces:
        return None
    number = issue.reference.number
    keys = {piece.title: f"#{number}.{at}" for at, piece in enumerate(pieces, 1)}
    return [
        Work(
            key=keys[piece.title],
            reference=issue.reference,
            title=piece.title,
            size=PIECE_SIZE,
            sized_by="split",
            toolchain=toolchain,
            blockers=tuple(keys[title] for title in piece.after if title in keys),
        )
        for piece in pieces
        if piece.issue is None
    ]


def size_issues(
    issues: Sequence[LabelledIssue],
    store: Store,
    toolchains: Toolchains,
    size: Sizer,
) -> tuple[list[Work], int]:
    """The work of each issue, without links yet, and the sizing tokens spent."""
    found: list[Work] = []
    spent = 0
    for issue in issues:
        plan = store.plan(issue.reference)
        if plan and (sections.refusal(plan) or sections.already_done(plan)):
            continue
        named = planned_profile(plan, "")["named"] if plan else []
        toolchain = toolchains.of(named)
        key = f"#{issue.reference.number}"
        pieces = _pieces(issue, plan, toolchain) if plan else None
        if pieces is not None:
            found.extend(pieces)
            continue
        planned = sections.category(plan).get("size") if plan else None
        sized_by: SizedBy = "plan"
        if planned is None:
            planned, used = size(issue)
            spent += used
            sized_by = "model"
        found.append(
            Work(
                key=key,
                reference=issue.reference,
                title=issue.title,
                size=planned,
                sized_by=sized_by,
                toolchain=toolchain,
            )
        )
    return found, spent


def with_blockers(work: Sequence[Work], github: GitHub) -> list[Work]:
    """The work, each after its issue's open blockers.

    A blocker the work covers names its keys; one it does not is listed as
    outside, by its `<owner>/<repository>#<number>`. A blocker whose split
    filed every piece as an issue blocks nothing itself.
    """
    keys: dict[IssueReference, list[str]] = {}
    for item in work:
        keys.setdefault(item.reference, []).append(item.key)
    linked: list[Work] = []
    blocking: dict[IssueReference, tuple[list[str], list[str]]] = {}
    for item in work:
        if item.reference not in blocking:
            inside: list[str] = []
            outside: list[str] = []
            for blocker in github.blocked_by(item.reference):
                if not blocker.open:
                    continue
                reference = blocker.reference
                if reference in keys:
                    inside.extend(keys[reference])
                else:
                    outside.append(f"{reference.slug}#{reference.number}")
            blocking[item.reference] = (inside, outside)
        inside, outside = blocking[item.reference]
        linked.append(
            replace(
                item,
                blockers=(*item.blockers, *inside),
                outside=tuple(outside),
            )
        )
    return linked
