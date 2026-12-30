---
name: new-project
description: Create a GitHub repository that Wonka can work in, in an organization where the Wonka GitHub App is installed, with a skeleton holding the agent guidelines, a Makefile, CI and the first milestone's dependencies, then hand over to plan-to-issues. Use when the user wants to start, create, set up or bootstrap a new project or repository for Wonka, or asks where to put a project idea before planning it.
license: Apache-2.0
metadata:
  source: https://github.com/moises-querol/wonka
---

# New project

Create a repository Wonka can work in, then hand over to the
`plan-to-issues` skill to plan it. Wonka's agents cannot install packages, so
the skeleton already holds what the first milestone needs. Nothing is created
until the user approves, because a repository in the wrong place or with the
wrong stack is tedious to undo.

All commands use the GitHub CLI (`gh`) with the user's own login.

## 1. Pick the owner

The repository goes to an organization where both hold:

- **The login can create repositories.** List the organizations with their
  role:

  ```bash
  gh api user/memberships/orgs --jq '.[] | select(.state == "active") | [.organization.login, .role] | @tsv'
  ```

  An `admin` can always create one. A `member` can only when the
  organization lets members do so: check
  `gh api orgs/<org> --jq .members_can_create_repositories` (and
  `members_can_create_private_repositories` for a private one). A missing or
  `false` value counts as no.
- **The Wonka GitHub App is installed.** Find which App is Wonka's: the
  `app_id` under `[github]` in `~/.wonka/config.toml`, or ask the user for its
  name. Then list the organization's installations:

  ```bash
  gh api orgs/<org>/installations --jq '.installations[] | [.app_id, .app_slug, .repository_selection, .id] | @tsv'
  ```

  It is installed when a line has its ID or name. Only organization owners
  may list installations; when the call is refused, count the App as not
  confirmed.

Then:

- One organization matches: use it without asking, and say so.
- Several match: ask the user which one.
- None matches: stop. Say, for each organization, what is missing, such as
  "members may not create repositories" or "the App is not installed". Never
  fall back to the user's personal account, and do not install the App or
  change its access yourself.

## 2. Get the brief

Ask only for what the user has not said:

- **Name**, in lowercase with hyphens. Check it is free:
  `gh repo view <org>/<name>` must fail with "Could not resolve".
- **Visibility**: private unless the user asks for public.
- **Stack**: Python with `uv` by default. Wonka works best with it. For any
  other stack, warn that Wonka supports it less well, and suggest vendoring
  the dependencies into the repository, so tests run without an install.
- **What the first milestone builds**, in a sentence or two, to decide its
  dependencies: the libraries its code imports, plus the test, lint and docs
  tools. Keep the list to what that milestone really uses.

## 3. Show the plan and wait

Show in one message, and create nothing yet:

- the owner and the name, the visibility, and why that owner was picked
- each skeleton file with a one-line summary, and the full text of
  `AGENTS.md` and the `Makefile`
- the first milestone's dependencies, each with its version constraint
- the labels it will add, and whether the App sees every repository of the
  organization or only selected ones (`repository_selection` above)

Iterate until the user approves. No repository, commit or label before that.

## 4. Build the skeleton

Write it in a new, empty local folder named after the repository.

- `AGENTS.md`: how to set up, test and lint, the code style, Conventional
  Commits, "fix a bug test first", and where docs go (`README.md` for users,
  `docs/architecture.md` for the design). Add that agents cannot install
  dependencies: Wonka itself adds the Python, Node, Go, and Rust packages a plan
  lists.
- `CONTRIBUTING.md`: the development setup and the `make` targets.
- `Makefile` with at least:
  - `test`: runs the tests. Add one smoke test, so the suite passes before
    any code exists.
  - `lint`: checks formatting and lint without changing files.
  - `docs`: builds or checks the docs and fails on a broken link.
- A CI workflow, such as `.github/workflows/ci.yml`, that runs `make lint`,
  `make test` and `make docs` on pull requests and pushes to the default
  branch.
- `docs/architecture.md`: a stub with the title and a line saying the design
  comes next; `plan-to-issues` fills it.
- `README.md`: the name and the one-line idea.
- `.gitignore` for the stack.
- The first milestone's dependencies, installed and locked. For Python with
  `uv`, `uv init`, then `uv add` and `uv add --dev` each one, and commit
  `pyproject.toml` and `uv.lock`. For another stack, use its own tool and
  commit its lock file, or the vendored copies.

Run `make test`, `make lint` and `make docs` in the folder, and fix the
skeleton until they pass.

## 5. Create it

Commit the skeleton as one commit, then create the repository from it:

```bash
git init -b main
git add -A
git commit -m "chore: add the project skeleton"
gh repo create <org>/<name> --private --source . --remote origin --push   # or --public
```

Add the labels; `--force` keeps a label that already exists:

```bash
gh label create wonka --repo <org>/<name> --description "Issues for Wonka" --force
gh label create question --repo <org>/<name> --description "Needs a decision from a person" --force
```

Use the label Wonka works on instead of `wonka` when the user set another
(`label` under `[github]` in `~/.wonka/config.toml`).

Then confirm the App can see the repository. When its `repository_selection`
is `all`, it does. When it is `selected`, it does not yet: give the user the
installation's page,
`https://github.com/organizations/<org>/settings/installations/<installation id>`,
to add the repository, and say Wonka cannot work on it until then.

## 6. Hand over to `plan-to-issues`

Go on with the `plan-to-issues` skill in the new repository's folder, which
covers the planning and Wonka's limits. Tell it: the skeleton already holds
the first milestone's dependencies, so the first milestone needs no `build:`
issue. Later milestones still get one when they add packages.

When `plan-to-issues` is not available, say so, and stop here with the
report below.

## 7. Report

Show what exists now in a table, with links:

| Item | Result |
| --- | --- |
| Repository | Its URL, and whether it is private or public |
| Owner | The organization, and why it was picked |
| Wonka App | Whether it sees the repository |
| Plan | The milestones `plan-to-issues` created, or "not yet" |

End with a **Suggested next step**, the first of these that applies: give the
App access to the repository, plan the project, or label the first
milestone's issues `wonka`. The user adds that label; do not add it to issues
yourself.

## Without a shell or a logged-in `gh`

When you cannot run commands, or `gh` is missing or not logged in, do not try
other credentials. Ask the user which organization to use, and tell them it
needs the Wonka App installed and their right to create repositories in it.
Then give them, after the same approval as step 3:

- each skeleton file's full contents, with its path
- the commands of steps 4 and 5, in order, to run themselves, with the
  dependency commands written out for their stack

On GitHub Enterprise, add `--hostname <host>` to `gh api`, and use that host
instead of `github.com` in links.
