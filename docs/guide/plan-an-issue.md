# Plan an issue

## Write and edit a plan

`wonka plan <issue>` writes the plan, saves it in Wonka's database, and
prints it. `apply` carries out whatever the plan says, and running `plan` again
replaces it.

The plan is yours to edit: `wonka plan --edit <issue>` opens it in
`$VISUAL` or `$EDITOR` (`vi` without either) and saves it when the editor exits
successfully, unless you left it empty. Editing holds the issue, so no other
command works on it until the editor closes.

## Acceptance criteria

The review checks the work against the plan's `## Acceptance criteria`. They
keep any criteria the issue lists, except those that only ask for the tests,
lint, or CI to pass: the review cannot run commands to judge them, and CI
checks them anyway.

## Steps only you can do

A step the agents cannot do, under the limits in [Safety](safety.md), is not
planned as work. The plan lists it under `## For a person`, and the pull request
description ends with that list, so you see what is left to do by hand.

A check that needs Docker or the network, which Wonka's sandbox lacks, is
planned as a CI job, such as one with a `services:` container, rather than left
to you to run; only the workflow edit is yours.

## New packages

A plan may ask for Python, Node, Go, and Rust packages under `## Dependencies`,
and Wonka adds or updates them itself, as [Approving packages](approving-packages.md) says.

They go under `## For a person` when `new_packages` is `never` or the folder has
an install command of its own.

- An issue that names a registry only by name, such as "from PyPI", means that
  toolchain's official public registry.
- For any other registry, or when it is unclear which one, the plan asks under
  `## For a person` for the registry's full URL, and asks Wonka for no package
  from it.
- A package wanted through an extra or a feature, such as `pyright[nodejs]`, is
  asked for by the name of the package that the extra adds.
- A plan that asks for a registry by name, such as `### PyPI`, is rejected.
- A request for a package already there in a version it allows changes nothing,
  so the issue stops before its first round; comment `/wonka plan <guidance>` to
  plan it afresh.

## Refused issues

Wonka refuses an issue whose purpose:

- breaks Wonka's security rules, such as reading credentials;
- is mostly deletion;
- or has nothing to do with the repository.

The plan then holds only a `## Refused` heading and the reason, and `plan`
exits 1. `apply` will not carry it out unless you replace the plan with `--edit`.

## Issues that need several pull requests

When the issue needs more than one pull request, the plan holds only a
`## Split` section, with one `### <title>` piece per pull request. `apply` will
not carry out a split; `work` files its pieces as sub-issues instead.

### What a piece holds

| Field | Holds |
| --- | --- |
| `Repository:` | The repository the piece changes |
| `Scope:` | What the piece does |
| `Acceptance criteria:` | What its work is reviewed against |
| `Agreements:` | What it shares with the other pieces, such as names, versions, or settings |
| `After:` | The pieces that must merge first |

A split whose piece names a repository Wonka may not change, lists no criteria,
or already names an issue, is not saved.

### How the pieces are filed

- Each piece becomes an issue of the issue's repository, without labels, whose
  text is the piece's section and a line `Part of <owner>/<repo>#<number>`.
- Each one is a GitHub sub-issue of the issue, and a piece with `After:` is
  blocked by the pieces it names.
- Wonka renames each piece's heading in the plan after its issue, such as
  `### Add the setting (acme/tracker#43)`. A piece named this way is never
  filed again, so a `work` that was interrupted files only the rest.

### How the pieces are worked on

- `work` and `serve` take the sub-issues of a labelled issue as if they were
  labelled, in parallel like any issues, under `--workers` and the open pull
  request limit. A piece waits only for its blockers.
- Each changes the repository its piece's `Repository:` names; a
  `wonka:<owner>/<repository>` label on it changes nothing.
- The issue's label is checked before each step of its sub-issues, so taking
  it off stops them too.
- A sub-issue Wonka filed follows only the issue's label: a `wonka` label on
  the sub-issue itself changes nothing.
- `/wonka plan <guidance>` on the issue plans it again only while none of its
  pieces is filed; after that, Wonka answers with its sub-issues. Comment on
  them instead.

### When the issue closes

- The issue's status comment lists each sub-issue with its repository, its
  state, and its pull request. Once every sub-issue is closed, Wonka closes
  the issue.
- A labelled issue with a labelled sub-issue that a person made, open or
  closed, is a tracker: `work` and `serve` skip it and say why, and work its
  sub-issues instead. Closing it is left to you.

## Issues only a person can do

When everything the issue asks for is out of the agents' reach, such as
changing a CI workflow, the plan has no `## Steps` and lists the work under
`## For a person`.

- `apply` will not carry it out, unless the issue's pull request is still open:
  then it goes on with that.
- Do the work by hand and close the issue, or comment `/wonka plan <guidance>`
  to plan it again.

## Issues already done

When the repository already does everything the issue asks for, the plan has no
`## Steps` and gives the evidence under `## Already done`.

- `apply` will not carry it out, and `work` closes the issue, showing the
  evidence in its status comment.
- An issue whose pull request is still open stays open, and its pull request
  goes on.
- If the issue is not done, reopen it and comment `/wonka plan <guidance>`:
  Wonka leaves a reopened issue open until a new plan.
