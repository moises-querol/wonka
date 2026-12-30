---
name: open-issue
description: Open a GitHub issue labelled bug or question to track a problem for later. Use when you find a bug you cannot fix within the current task, when a question only a person can answer blocks you, or when someone asks you to "open an issue", "file a bug", or "track this for later".
license: Apache-2.0
metadata:
  source: https://github.com/moises-querol/wonka
---

# Open an issue for later

Turn a problem you cannot solve now into an issue a person can pick up later,
instead of working around it or leaving it in a chat log.

## 1. Pick the kind

- `bug`: behavior that is wrong, such as a failing or flaky test, a crash,
  or code that does not do what its documentation says.
- `question`: a decision or fact only a person can supply, such as which of
  two behaviors is intended.

Anything else, such as a feature request, is not for this skill.

## 2. Find the repository

The issue goes to the repository you are working in. Read its address with
`git remote get-url origin`, and take `<owner>/<repo>` from it. Ask the user
when there is no remote or you are not in a repository.

## 3. Write it

- **Title**: one line that says what is wrong or what is asked, in the
  style the repository's recent issues use. Without a clear style, use
  Conventional Commits: `fix(<area>): <what is wrong>` for a bug,
  `question(<area>): <what is asked>` for a question.
- **Body**: when the repository has `.github/ISSUE_TEMPLATE/<kind>.md`
  (`bug.md` or `question.md`), keep each of its `##` headings in order, fill
  each one, and drop its front matter and `<!-- -->` hints. Without one, use
  these headings:
  - bug: `## What happened`, `## What should happen`, `## Steps to reproduce`
  - question: `## Question`, `## Context`, `## Notes`
- State what you observed: the exact error, the command, and the files
  involved. Link the pull request, issue, or commit you were working on.
- Never include credentials, tokens, environment values, or private data.

## 4. Check for a duplicate

With the GitHub CLI (`gh`), list open issues of the same kind whose title
matches:

```bash
gh issue list --repo <owner>/<repo> --state open --label <kind> --search "<key words> in:title"
```

When one already covers the problem, do not open another: give the user its
link, and add a comment to it only when you have something new.

## 5. Confirm, then open it

When a person is working with you, show them the title and body and wait for
their approval. When you run unattended and were told to file issues, go on.

Write the body to a file, then:

```bash
gh label create <kind> --repo <owner>/<repo> 2>/dev/null || true
gh issue create --repo <owner>/<repo> --label <kind> --title "<title>" --body-file <file>
```

The first command creates the label when the repository lacks it, and does
nothing otherwise.

Report the issue's title and the URL `gh issue create` prints. End with a
**Suggested next step**: what a person has to do or decide about it, or the
work you go on with meanwhile. When you filed several, list them in a table
with the title, kind, URL and next step of each.

## Without `gh` or a shell

When you cannot run commands, or `gh` is missing or not logged in, do not
try other credentials. Give the user the title and the body, and this link,
with the title URL-encoded, so they open the issue themselves:

```text
https://github.com/<owner>/<repo>/issues/new?labels=<kind>&title=<title>
```

They paste the body into the form. On GitHub Enterprise, use the host of the
repository's remote instead of `github.com`.
