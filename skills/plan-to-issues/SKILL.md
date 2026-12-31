---
name: plan-to-issues
description: Turn a project idea into an architecture doc and a set of scoped GitHub issues, grouped into milestones as incremental MVPs and linked with "blocked by" relationships so Wonka can work independent issues in parallel. Use this whenever the user describes a project or a big feature and wants it planned, broken down, turned into issues, tickets, milestones, a roadmap or MVPs, or wants an architecture or design doc before building, even if they don't say "issues".
license: Apache-2.0
metadata:
  source: https://github.com/moises-querol/wonka
---

# Plan to issues

Take a rough idea to a reviewed design and a backlog that Wonka can work in
parallel, one milestone at a time. The user reviews before anything is
created, because a wrong plan turned into 30 issues is expensive to undo.

Every issue is written for Wonka, so read [Writing for Wonka](#writing-for-wonka)
before drafting the issue list: its limits decide how the work is split.

## 1. Understand the idea and the repository

- Restate the idea as a short, clear brief. Fix vague or inconsistent parts and
  say what you changed. Where the brief is ambiguous, pick the sensible reading
  and flag it, such as whether alerts cover everything or only favourites.
- Read the repository: tracked files, `AGENTS.md` or `CLAUDE.md`, `README.md`,
  `CONTRIBUTING.md`, the build and CI setup, and existing issues, labels and
  milestones (`gh issue list`, `gh label list`,
  `gh api repos/{owner}/{repo}/milestones`). The plan has to fit the stack and
  rules already there.
- Check Wonka's current limits, since they change: `wonka --help` when it is
  installed, and its user guide,
  <https://github.com/moises-querol/wonka/blob/main/docs/GUIDE.md>,
  which links to a page per topic. Note the
  label it works on (`[github] label` in `~/.wonka/config.toml`, `wonka` by
  default).
- Decide whether the product has a visual surface: output a person looks at.
  Examples include a web, mobile or desktop app, a game or 3D scene, charts,
  HTML emails, PDFs or a terminal interface. A product without one, such as an
  API, a library or a worker, is planned as today, with none of the visual
  steps below.

## 2. Draft in chat, and wait for approval

Show both drafts in one message. Create nothing yet.

**Architecture draft:** overview diagram, the main flows with their statuses
and failure handling, data model, technology choices each with a one-line
reason, open decisions, risks and out-of-scope items. Name real risks plainly,
such as an unofficial API that can break or a provider whose terms are
unchecked. For a product with a visual surface, add a "Look and feel" section:
the references, tone, brand assets and target devices, and the concrete
direction the user approved.

**Issue list:** one table per milestone with columns `#`, `Issue` and
`Depends on`, and a "Done when" line for each milestone. Then:

- Which issues can start at once, and which to do first because they carry the
  most risk.
- The changes you made to the user's brief, and why.
- Questions, numbered, only for decisions that change the plan. Offer a default
  for each.
- For a product with a visual surface, ask for references, tone, brand assets
  and target devices before the drafts are approved; when the user has none,
  propose a concrete direction and ask them to approve it.

Iterate until the user approves. Fold in each answer everywhere it reaches: a
new market, for example, changes the data model, the prompt, the provider
choice and the risks, not only one line.

### Shaping the milestones

- **Incremental MVPs:** each milestone ends with something that works end to
  end and can be demonstrated.
- **Design foundation first:** the first milestone with a visual surface gets a
  design foundation issue, before its screens, that sets up the shared styles
  and components that suit the product. That milestone's screen issues are
  blocked by it.
- **Visual polish before refactor:** end each milestone that changes a visual
  surface with a visual polish issue, blocked by that milestone's other visual
  issues and blocking its `refactor:` issue.
- **Parallel issues:** split by seams that touch different files, such as a
  pure client module, a parser or a schema. Give each its own interface and
  fakes, so it can be built and tested before its neighbours exist.
- **Explicit dependencies:** an issue depends only on what it really needs.
  Prefer fewer, accurate links over chains that make everything sequential.
- **Runnable locally from the start:** the first milestone sets up a local run,
  such as Docker Compose. Every issue that needs a GPU, paid API, credentials or
  email also adds a local stand-in, such as a fake server, sample data, a
  local-only sign-in or a mail catcher, so the whole system runs on a laptop.
  Production hardening is a separate, later issue.
- **Size:** one focused change per issue. Split anything spanning several
  pages, services or concerns.
- **Refactor and performance last:** end every milestone with a
  `refactor:` issue, blocked by every other issue in that milestone, that
  reviews the milestone's code for duplication, modules grown too large and
  slow paths, fixes what it finds without changing behaviour, and measures
  any speed-up it claims.

## 3. Write the docs

When the user approves, write the docs before creating issues, so the issues
can point to them.

- `docs/architecture.md` holds the design, including the "Look and feel"
  section for a product with a visual surface. Put user-facing features in
  `README.md` and have the architecture doc refer to it, so each fact lives in
  one document.
- Fix every sentence in `README.md` the plan makes false, and add doc rules to
  `AGENTS.md` if the repository has one.
- If the user asks for cleanup, remove template leftovers that do not apply,
  such as example text from another project or ignore patterns for tools not
  used. Show what you removed and why, and keep anything still in use.
- Run the project's checks if any non-Markdown file changed. Do not commit
  unless asked, but warn that issues pointing at uncommitted docs will not find
  them.

## 4. Scope and create the issues

Write a plan file in the scratchpad, following the format in
`scripts/create_issues.py`, then run it:

```bash
python3 -I <skill-dir>/scripts/create_issues.py plan.json            # validate only
python3 -I <skill-dir>/scripts/create_issues.py plan.json --create   # create
python3 -I <skill-dir>/scripts/create_issues.py plan.json --create --update key1,key2
```

It needs `python3`, standard library only, and `gh` logged in with your own
account. Without them, or when you cannot run commands, give the user each
milestone and issue as text, in the order above, with its dependencies, so
they create them by hand.

Validation checks that dependencies exist, come earlier in the list and form no
cycles, and that titles fit in 100 characters. Creating is safe to re-run: a
state file next to the plan records what already exists. After creating, the
script counts the "blocked by" links on GitHub and compares them with the plan.

Each issue body uses these sections:

```markdown
## Goal
One or two sentences on the outcome.

## Scope
- Concrete things to build, with names: commands, routes, tables, env vars.

## Out of scope
- Neighbouring work that another issue owns. Optional.

## Acceptance criteria
- [ ] Checkable statements about behaviour.

## Tests
How it is tested, with fakes and no network where possible.

## Needs a person
- Decisions, credentials, manual checks or reviews. Optional.

The design is in `docs/architecture.md`.
```

For a visual issue, the acceptance criteria name its states and sizes, such as
hover, focus, disabled and error states, and the breakpoints or screen sizes,
and the body has a "Needs a person" step to look at the result.

Titles follow the repository's commit convention, such as
`feat(api): add stock search`.

## 5. Label and report

- Add the repository's `question` label, or create one, to issues that cannot
  start until the user decides something, such as a provider, a host or a design
  direction. Tasks a person does partway through are not questions.
- Do not add the Wonka label: the user adds it, one milestone at a time.
- Report the issues in a table, one row each, grouped by milestone. "Waits for"
  names the issues that block it, the user's decision, or nothing:

  | Milestone | Issue | Waits for |
  | --- | --- | --- |

- After the table, name anything still uncommitted.
- End with a **Suggested next step**: the decision the user has to make first,
  or else the milestone to label for Wonka first, and why.

## Writing for Wonka

- It plans and builds without a person reviewing the plan, so every issue needs
  complete scope and acceptance criteria.
- It waits on GitHub "blocked by" relationships, not on text in the body, so
  create the links.
- Its agents usually cannot install dependencies, change CI workflows, reach the
  network or run Docker. Add one `build:` issue per milestone that adds that
  milestone's packages, blocking the rest. Put workflow changes and manual
  checks under "Needs a person".
- It may only support some toolchains. Wonka is built around `uv`, so try one
  issue in any other stack, such as Node, alone before labelling the rest.
- Label one milestone at a time. Keep issues that need the user's input
  unlabelled until the input is on the issue.
