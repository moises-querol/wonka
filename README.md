<p align="center">
  <img src="assets/wonka.png" alt="Wonka logo: a gold top hat with a W" width="240">
</p>

<h1 align="center">Wonka</h1>

<p align="center">
  <a href="https://github.com/moises-querol/wonka/actions/workflows/ci.yml"><img src="https://github.com/moises-querol/wonka/actions/workflows/ci.yml/badge.svg" alt="CI"></a>
  <img src="https://img.shields.io/badge/python-3.11%2B-blue" alt="Python 3.11+">
  <a href="https://github.com/moises-querol/wonka/blob/main/LICENSE"><img src="https://img.shields.io/badge/license-Apache%202.0-blue" alt="Apache 2.0 License"></a>
</p>

Wonka turns your GitHub issues into reviewed pull requests. Label an issue,
and it **plans the work**, **writes the code and tests**, and **opens a pull
request** for you to review.

<p align="center">
  <a href="#install-and-set-up">Install</a> ·
  <a href="https://github.com/moises-querol/wonka/blob/main/docs/GUIDE.md">User guide</a> ·
  <a href="https://github.com/moises-querol/wonka/blob/main/docs/FAQ.md">FAQ</a> ·
  <a href="#get-help">Get help</a>
</p>

## Use Wonka on your team

Your team runs one Wonka for everyone, so there is nothing to install. It
works on **Python, Go, Rust, and Node** repositories without setup, including one
that mixes them, such as a Python API with a Node app in `web/`. Other languages
can work by naming their install and test commands and an image in the config
file.

1. **Label an issue `wonka`.** Pick one that asks for one focused change,
   small enough to review in one sitting.
2. **Wait for the pull request.** At its next run, Wonka plans the issue,
   labels it `wk-planned`, writes the code on a `wonka/<number>-…` branch, and
   opens a draft pull request. A status comment on the issue shows how far it
   got, and why it stopped if it could not finish.
3. **Review the pull request** as you would a colleague's. Wonka addresses
   your comments and failed CI checks, and marks the pull request ready for
   review once it is green, as the feature list below says.

To change how Wonka treats your repository, such as whether its pull requests
start as drafts, which branch work starts from, or which CI checks to ignore,
commit a `.wonka.yaml` to the default branch, as the user guide's "A
repository's own settings" section shows; you need no access to Wonka's
config. An issue meant for another branch, such as a backport to
`release-2.x`, names it with a `Base: release-2.x` line in its body.

Comment `/wonka cancel` to stop work on an issue, and `/wonka help` to list
the commands. An issue labelled `wk-stuck` needs a person: its status comment
says why. A repository that reaches its daily token limit starts no more work
until the next UTC day, and carries on by itself then, as the user guide's
`[budget]` setting says. A `wk-base-broken` issue marks a failed check on the
base branch, not on one of your issues.

## What Wonka does for you

- **Plans before it codes.** Each plan has acceptance criteria, and the code
  is checked against them. Steps only you can do are listed in the pull
  request.
- **Opens pull requests that pass** the repository's tests and its own review
  against the plan. Work it cannot finish becomes a draft that lists what is
  unmet.
- **Follows up** on your review comments, failed CI checks, and conflicts with
  the base branch.
- **Splits large issues**, even across repositories, into sub-issues it files
  and works on.
- **Files what it cannot solve** as `bug` or `question` issues, linked from
  the pull request, and works the bugs itself when configured to.
- **Merges small work itself** once checks pass, with `[github] auto_merge`
  set, through the merge queue where the base branch requires one.
- **Learns your repository.** Mistakes caught in review become lessons that
  later issues follow.
- **Follows your rules** in `AGENTS.md`, `CONTRIBUTING.md`, and the Agent
  Skills in `.agents/skills/` or `.claude/skills/`.
- **Picks a model for each job**, so a strong model plans while a cheaper one
  writes commit messages.
- **Shows what each issue cost**, in tokens by model, and **estimates a
  milestone** before it starts: its tokens and finish date, from the
  project's own history.
- **Shows every issue at a glance** on a local web page, `wonka dashboard`,
  that updates itself: each repository, each issue's step, how its runs and
  rounds went, and whether its pull request's checks pass, a review asks for
  changes, or it conflicts, with a page per issue for its plan, tests,
  reviews, and tool calls, an inbox of the issues across every repository
  that wait for a person, and an operations view of tokens per day by model
  or repository, each repository's spend against its budget, and Wonka's
  health.
- **Keeps a budget**: an optional daily token limit for each repository.
- **Keeps little**: it deletes an issue's clone when the issue finishes and
  its records 30 days later, and `[retention]` can keep nothing but the
  history estimates read.

## Set up Wonka for your team

One person installs Wonka and runs it for everyone, on a machine that stays
on. The rest of the team only uses it from GitHub.

### What you need

- A **repository on GitHub**, github.com or a GitHub Enterprise host, whose
  tests pass. Wonka detects Python from a committed `uv.lock` that includes
  pytest, Go from `go.mod`, Rust from `Cargo.lock`, and Node from
  `package-lock.json`, at the root or
  in a top-level folder; another language can work once you name its install and test
  commands and its image, as the user guide shows. You need push access to it; forks
  are not supported.
- An **API key** for a model provider: Anthropic, OpenAI, Google Gemini,
  Moonshot AI (Kimi), DeepSeek, Qwen Cloud, Z.ai (GLM), Xiaomi MiMo, or
  OpenRouter. A local
  [Ollama](https://ollama.com) model works too.
- Linux or macOS, with [git](https://git-scm.com/downloads) 2.38 or later, the
  [GitHub CLI](https://cli.github.com/) (`gh`),
  [Podman](https://podman.io/docs/installation), and
  [passt](https://passt.top/). The installer below installs the missing ones
  with apt, dnf, or Homebrew.

Wonka runs the repository's own code, in every language, in a disposable
Podman container of its toolchain's image, never on its machine. The user
guide's safety rules say what the container can reach.

### Install and set up

```bash
curl -fsSL https://raw.githubusercontent.com/moises-querol/wonka/main/install.sh | bash
```

The installer installs the missing tools and Wonka, then runs `wonka setup`.
Homebrew has no passt: on macOS, Podman runs containers in a Podman machine,
which provides it. Without apt, dnf, or Homebrew, the installer names the
packages to install by hand; run it again once they are in.

`wonka setup` asks for the GitHub login, your model and its key, how pull
requests open, and the repositories to create the issue label on. It ends by
running the local checks: one `[PASS]` or `[FAIL]` line each, then how many
passed, failed, and could not be verified. Wonka needs Python 3.11 or later,
which the installer fetches when the system has none. To update Wonka, run the
installer again.

Each release is also published as a container image,
`ghcr.io/moises-querol/wonka`, with git, `gh`, and uv inside, so the host only
needs Podman and passt. The user guide's "In a container" section runs it.

### Try it on one issue

Before you run anything for the team, take one issue through by hand. This
needs no server, label, or webhook, and nothing changes on GitHub until
`wonka apply`. First check that Wonka can reach the repository:

```bash
wonka doctor https://github.com/<owner>/<repository>
```

Every line should say `[PASS]`; a `[FAIL]` line says what to fix. Then plan
an issue:

```bash
wonka plan https://github.com/<owner>/<repository>/issues/<number>
```

Wonka clones the repository and prints the plan, which it keeps in its
database: a summary, the steps, the tests, and the acceptance criteria the
code will be checked against. An issue it will not take, such as one too
vague to plan, prints `The issue was refused:` and the reason instead.
Change anything you would do differently with
`wonka plan --edit <issue-url>`, which opens it in your `$EDITOR`, then carry
it out:

```bash
wonka apply https://github.com/<owner>/<repository>/issues/<number>
```

This takes a few minutes and prints its progress, then the URL of the pull
request it opened. After you review it, run the same `apply` command again to
have Wonka address your comments.

While it runs, `wonka dashboard` shows its steps at
`http://127.0.0.1:8642/`.

### Turn it on for the team

`wonka work` takes the next action on every open issue labelled `wonka`, and
on the sub-issues it filed for them: it plans and implements new issues, and
follows up on pull requests. `wonka serve` acts on GitHub webhooks as they
arrive. Try it once by hand:

```bash
wonka work <owner>/<repository>
```

To keep both running, the repository ships systemd user units in `deploy/`;
the user guide installs them on a server and covers cron instead, webhooks,
and spending caps. Give Wonka its own GitHub App or machine user, as it also
explains: GitHub does not let a token's owner approve the pull requests Wonka
opens with it.

### Commands

| Command | What it does |
| --- | --- |
| `wonka setup` | Guided first run: writes `~/.wonka/config.toml` and `~/.wonka/.env` |
| `wonka doctor [<url>]` | Checks the setup and repository access, and prints the settings a repository's `.wonka.yaml` resolves to |
| `wonka plan [--edit] [--profile <name>] <issue-url>` | Writes and prints the plan for an issue; `--edit` opens the saved plan in `$EDITOR` instead; `--profile` runs every role of the call with that model profile |
| `wonka apply [--profile <name>] <issue-url>` | Carries out the issue's plan, or follows up on its pull request |
| `wonka work [--workers N] [--yolo] [--profile <name>] [<owner>/<repository>]` | Takes the next action on every open issue labelled `wonka` and the sub-issues it filed for them, up to `N` at once; `--yolo` merges every green pull request |
| `wonka serve` | Acts on GitHub webhook deliveries as they arrive, keeps the ones it accepted across a restart, and lets running actions finish when stopped |
| `wonka estimate [--milestone <name>] [--workers N] <owner>/<repository>` | Estimates the tokens and finish date of every open issue labelled `wonka`, or of one milestone's, with `N` worked at once |
| `wonka status [--all] [--json]` | Lists the issues Wonka is working on, with their status, pull request, last update, and tokens; `--all` adds finished ones; `--json` prints exact totals for scripts |
| `wonka dashboard [--port N]` | Serves a read-only page that opens on an overview of every repository, then pages of their issues, steps, and pull request checks, reviews, and conflicts, a page per issue, an inbox of the issues waiting for a person, and an operations view of token usage, budgets, and Wonka's health at `http://127.0.0.1:8642/`, or port `N`, until Ctrl+C |
| `wonka log <issue-url>` | Prints the issue's log as JSON, for `jq` |
| `wonka lessons <owner>/<repository>` | Prints the lessons Wonka learned on a repository |
| `wonka clean [--purge]` | Records each open pull request's checks, review, and mergeability for the dashboard, deletes what issues whose pull request is merged or closed leave once `[retention]` says, and the sandbox containers a killed run left behind, and pulls the toolchain images again; `--purge` deletes their clones, logs, and plans now, but keeps the history estimates read |
| `wonka sandbox <issue> [--folder <folder>] [-- <command>]` | Opens an issue's clone in its Podman container, with a shell or to run a command; `--folder` picks a folder's toolchain; changes are lost on exit unless you add `--write` |
| `wonka db <action>` | Shows the database's schema revision (`current`) or its revisions (`history`), or upgrades (`upgrade [<rev>]`) or downgrades it (`downgrade <rev>`), copying the database first; `downgrade` asks first unless `--yes` |
| `wonka completion <shell> [--install \| --refresh]` | Prints the Tab completion script for `bash`, `zsh`, or `fish`; `--install` writes it where the shell loads it, which `wonka setup` offers; `--refresh` rewrites only a stale installed one |

Add `--debug` to any command for the full log, and run `wonka --version` to
see which version is installed.

## Use Wonka's skills in your own agent

Wonka's skills, such as filing a bug for later, starting a project in a
repository Wonka can reach, or turning a project idea into milestones of
issues for Wonka, work in Claude Code, Codex, Gemini CLI, Kimi
Code CLI, and other agents that read the open Agent Skills format. Install them with any POSIX shell:

```bash
curl -fsSL https://raw.githubusercontent.com/moises-querol/wonka/main/skills/install.sh | sh
```

The user guide says where they go, how to update them, and which skills there
are.

## Get help

- **Something went wrong:** the
  [FAQ](https://github.com/moises-querol/wonka/blob/main/docs/FAQ.md) says
  what to check first and how to report a problem.
- **A bug or a feature idea:** open an
  [issue](https://github.com/moises-querol/wonka/issues/new/choose) from its
  template.
- **A vulnerability:** follow the
  [security policy](https://github.com/moises-querol/wonka/blob/main/SECURITY.md).

## Learn more

- [User guide](https://github.com/moises-querol/wonka/blob/main/docs/GUIDE.md):
  every command and setting, lessons, running unattended, other providers, a
  GitHub App, and safety.
- [Architecture](https://github.com/moises-querol/wonka/blob/main/docs/ARCHITECTURE.md):
  how Wonka works inside.
- [Contributing](https://github.com/moises-querol/wonka/blob/main/CONTRIBUTING.md):
  work on Wonka itself.

## License

Wonka is released under the [Apache License 2.0](https://github.com/moises-querol/wonka/blob/main/LICENSE).
