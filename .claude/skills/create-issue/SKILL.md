---
name: create-issue
description: Draft a GitHub issue for the Wonka repository from its issue templates, show it to the user, and post it only after they approve. Use when the user asks to create, write, file, open, or post an issue, feature request, or bug report for Wonka.
---

# Create a Wonka issue

Issues on this repository are read by people and by Wonka itself (`wonka plan`
turns an issue into a plan), so they must follow the templates exactly and
state observable behavior.

## 1. Pick the template

- `.github/ISSUE_TEMPLATE/feature.md` for new behavior or a change to existing
  behavior.
- `.github/ISSUE_TEMPLATE/bug.md` for behavior that is wrong.

Read the template every time; it may have changed. Keep every `##` heading in
its order, and drop the `<!-- -->` hints and the front matter.

## 2. Draft

- **Title**: Conventional Commits summary, as in `AGENTS.md`:
  `<type>(<scope>): <description>`, for example
  `feat(workspace): add status and clean commands for issue folders`. Use
  `feat` for features and `fix` for bugs. The scope names the affected part
  (`implement`, `plan`, `git`, `workspace`, `cli`, ...).
- **Problem / What happened**: what is missing or wrong today and who is
  affected. No solution here.
- **Proposed change**: behavior, not implementation.
- **Acceptance criteria**: one checkbox per observable outcome, each one
  checkable from the code or its tests. Wonka's review agent judges the work
  against exactly these lines and cannot run commands, so leave out vague ones
  such as "works well", and ones every change must meet anyway, such as the
  tests, lint, or CI passing: the rounds and CI check those. Always include:
  - a criterion that tests cover the new behavior, and
  - a criterion for `docs/GUIDE.md`, `README.md`, and/or `docs/ARCHITECTURE.md`
    when the change touches what `AGENTS.md` says they document. Read
    `README.md` before writing it: a change to what an existing command does,
    or to how a user approves or follows the work, makes its feature list,
    walkthrough, or command table stale, so name `README.md` too.

  List at most eight, the same limit the plan prompt sets: the plan carries
  over every criterion of the issue, so more would not fit in it. Merge
  related outcomes into one item, leave out what existing tests already
  guarantee, and move constraints on how the code is built to **Notes**.
- **Out of scope**: related work that must not be done in this issue, or
  "None".
- **Notes**: affected files and existing code to reuse. Check that every file,
  function, and setting you name exists in the codebase before writing it.

Write the body to a file in the scratchpad directory, one file per issue.

## 3. Show it and wait

Show the user the title and the full body as it will appear, and name any
decisions they should check. Do not post until they approve this specific
issue. When drafting several issues, do them one at a time: draft, approve,
post, then the next.

## 4. Post

Find the repository from `git remote get-url origin`. Then:

```bash
gh api repos/<owner>/<repo>/issues -X POST \
  -f title="<title>" -F body=@<body file> --jq .html_url
```

When `gh auth status` reports no login, give that one command the token from
`.env` without printing it:

```bash
GH_TOKEN="$(grep '^GH_TOKEN=' .env | head -1 | cut -d= -f2- | sed -e 's/^["'\'']//' -e 's/["'\'']$//')" gh api ...
```

A 403 "Resource not accessible by personal access token" means the token
lacks Issues read and write on this repository. Stop and tell the user. Do
not try other credentials.

Report the issue URL.
