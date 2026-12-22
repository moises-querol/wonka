"""A split of acme/tracker#5 whose pieces Wonka filed as sub-issues.

The parser goes to acme/widgets on its own; the command and its docs both go
to acme/gadgets, in that order.
"""

from __future__ import annotations

from wonka.git import IssueReference
from wonka.settings import workspace_root
from wonka.workspace.issue import IssueWorkspace
from wonka.workspace.log import new_log

PARENT = IssueReference("acme", "tracker", 5)
PARSER = IssueReference("acme", "tracker", 10)
COMMAND = IssueReference("acme", "tracker", 11)
DOCS = IssueReference("acme", "tracker", 12)


def _piece(title: str, repository: str, issue: IssueReference | None) -> str:
    named = f" ({issue.slug}#{issue.number})" if issue else ""
    return (
        f"### {title}{named}\nRepository: {repository}\nScope: Do it.\n"
        "Acceptance criteria:\n- It works.\nAgreements: None\n\n"
    )


def split_plan(docs_filed: bool = True) -> str:
    return "## Split\n\n" + "".join(
        [
            _piece("Add the parser", "acme/widgets", PARSER),
            _piece("Add the command", "acme/gadgets", COMMAND),
            _piece(
                "Document the command", "acme/gadgets", DOCS if docs_filed else None
            ),
        ]
    )


def write_log(
    reference: IssueReference, repository: str, title: str = "x", **fields: object
) -> IssueWorkspace:
    """Give the issue a workspace whose log says it changes `repository`."""
    workspace = IssueWorkspace.for_issue(workspace_root(), reference)
    workspace.root.mkdir(parents=True, exist_ok=True)
    log = new_log(
        repository,
        {"url": reference.url, "number": reference.number, "title": title},
    )
    log.update(fields)  # type: ignore[typeddict-item]
    workspace.write_log(log)
    return workspace


def file_split(docs_filed: bool = True) -> None:
    """Plan the parent as the split and give each filed piece its log."""
    workspace = write_log(PARENT, "acme/tracker", "Ship the tool")
    workspace.store.save_plan(workspace.issue, split_plan(docs_filed))
    write_log(PARSER, "acme/widgets")
    write_log(COMMAND, "acme/gadgets")
    filed = [PARSER, COMMAND]
    if docs_filed:
        write_log(DOCS, "acme/gadgets")
        filed.append(DOCS)
    for piece in filed:
        workspace.store.set_parent(piece, PARENT)
