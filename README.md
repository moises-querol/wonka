<p align="center">
  <img src="assets/wonka.png" alt="Wonka logo: a gold top hat with a W" width="240">
</p>

<h1 align="center">Wonka</h1>

<p align="center">
  <a href="https://github.com/moises-querol/wonka/actions/workflows/ci.yml"><img src="https://github.com/moises-querol/wonka/actions/workflows/ci.yml/badge.svg" alt="CI"></a>
  <img src="https://img.shields.io/badge/python-3.11%2B-blue" alt="Python 3.11+">
  <a href="https://github.com/moises-querol/wonka/blob/main/LICENSE"><img src="https://img.shields.io/badge/license-MIT-green" alt="MIT License"></a>
</p>

Wonka turns your GitHub issues into reviewed pull requests. Label an issue,
and it plans the work, writes the code and tests, checks its own work, and
opens a pull request for you to review. When you leave comments or
CI fails, it comes back and fixes them.

## What Wonka does for you

- **Plans before it codes.** It writes a plan with acceptance criteria, then
  implements it and checks the code against them. Steps only you can do, such
  as changing a CI workflow, are listed in the pull request for you.
- **Opens pull requests that pass.** Wonka runs the repository's tests and
  reviews its work against the plan, and opens the pull request only when both
  pass.
- **Follows up.** It addresses your review comments, replying in each thread,
  fixes failed CI checks, and resolves conflicts with the branch the pull
  request targets.
- **Merges the smallest work itself.** With `[github]` `auto_merge` set, it
  squash-merges its own ready pull request once its checks pass, when the
  plan and the measured change are small and nothing is left to a person or
  to a review asking for changes.
- **Learns your repository.** Mistakes caught in review, and what blocked
  work that you finished by hand, become lessons that later issues follow
  when they change the same repository.
- **Follows your rules.** It reads `AGENTS.md`, `CONTRIBUTING.md`, and similar
  files, and writes code, tests, docs, and commit messages the way they ask.
- **Picks a model for each job.** Planning, coding, review, and the small
  tasks such as commit messages can each run on their own model and provider,
  so a strong model plans while a cheaper one writes commit messages.
- **Shows what each issue cost.** Wonka records the tokens of every model
  request, by model, so you can work out what an issue cost and compare
  combinations to find the most economical one that still does the job.

## Use Wonka on your team

Your team runs one Wonka for everyone, so there is nothing to install. It
works on repositories that use **Python, uv, and pytest**.

1. **Label an issue `wonka`.** Pick one that asks for one focused change,
   small enough to review in one sitting. If the plan comes back
   `## Too large`, Wonka posts the proposed split on the issue and opens no
   pull request until a person splits the issue or asks for one pull request.
2. **Wait for the pull request.** At its next run, Wonka plans the issue,
   labels it `wk-planned`, writes the code on a `wonka/<number>-…` branch, and
   opens a draft pull request. A status comment on the issue shows how far it
   got, and why it stopped if it could not finish.
3. **Review the pull request** as you would a colleague's. Wonka addresses
   your comments and failed CI checks, and marks the pull request ready for
   review once its checks pass.

Comment `/wonka cancel` to stop work on an issue, and `/wonka help` to list
the commands. An issue labelled `wk-stuck` needs a person: its status comment
says why.

## Set up Wonka for your team

One person installs Wonka and runs it for everyone, on a machine that stays
on. The rest of the team only uses it from GitHub.

### What you need

- A **repository on GitHub**, github.com or a GitHub Enterprise host, that
  uses Python, uv, and pytest: it has a committed `uv.lock` that includes
  pytest, and its tests pass. You need push access to it; forks are not
  supported.
- An **API key** for a model provider: Anthropic, OpenAI, Moonshot AI (Kimi),
  DeepSeek, or Xiaomi MiMo. A local [Ollama](https://ollama.com) model works too.
- Linux or macOS, with [git](https://git-scm.com/downloads), the
  [GitHub CLI](https://cli.github.com/) (`gh`), and
  [uv](https://docs.astral.sh/uv/getting-started/installation/).

Wonka runs the repository's tests on its machine without a sandbox, so read
the user guide's safety rules before you turn it on.

### Install and set up

```bash
uv tool install git+https://github.com/moises-querol/wonka
wonka setup
```

`wonka setup` asks for the GitHub login, your model and its key, how pull
requests open, and the repositories to create the issue label on, then checks
the result. Wonka needs Python 3.11 or later, which uv provides when the system
has none. Update it with `uv tool upgrade wonka-factory`.

### Check it on one issue

Before you turn it on for everyone, take one issue through by hand:

```bash
wonka plan https://github.com/<owner>/<repository>/issues/<number>
```

Wonka clones the repository and prints the path of the plan, such as
`~/.wonka/workspace/<owner>/<repository>/<number>/plan.md`. Read it and edit
anything you would do differently, then carry it out:

```bash
wonka apply ~/.wonka/workspace/<owner>/<repository>/<number>/plan.md
```

This takes a few minutes and prints its progress, then the URL of
the draft pull request. After you review it, run the same `apply` command
again to have Wonka address your comments.

### Turn it on for the team

`wonka work` takes the next action on every open issue labelled `wonka`: it
plans and implements new issues, and follows up on pull
requests. Run it from cron, and add `wonka serve` to act on GitHub webhooks
as they arrive:

```bash
wonka work <owner>/<repository>
```

The user guide covers cron, webhooks, a server, and giving Wonka its own
GitHub App identity.

### Commands

| Command | What it does |
| --- | --- |
| `wonka setup` | Guided first run: writes `~/.wonka/config.toml` and `~/.wonka/.env` |
| `wonka doctor [<url>]` | Checks the setup and repository access |
| `wonka plan <issue-url>` | Writes the plan for an issue |
| `wonka apply <plan.md>` | Carries out a plan, or follows up on its pull request |
| `wonka work [<owner>/<repository>]` | Takes the next action on every open issue labelled `wonka` |
| `wonka serve` | Acts on GitHub webhook deliveries as they arrive |
| `wonka status [--all]` | Lists the issues Wonka is working on: status, pull request, last update, and tokens: input, cache reads and writes, and output; `--all` adds finished ones |
| `wonka clean` | Deletes the clones of issues whose pull request is merged or closed, learning first from merged work that stopped unfinished |

Add `--debug` to any command for the full log, and run `wonka --version` to
see which version is installed.

## Learn more

- [User guide](https://github.com/moises-querol/wonka/blob/main/docs/GUIDE.md):
  every command and setting, lessons, running unattended, other providers, a
  GitHub App, safety, and what to do when something goes wrong.
- [Design](https://github.com/moises-querol/wonka/blob/main/docs/DESIGN.md):
  how Wonka works inside.
- [Contributing](https://github.com/moises-querol/wonka/blob/main/CONTRIBUTING.md):
  work on Wonka itself.

## License

Wonka is released under the [MIT License](https://github.com/moises-querol/wonka/blob/main/LICENSE).
