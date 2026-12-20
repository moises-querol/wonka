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
  <a href="#quick-start">Quick start</a> ·
  <a href="#set-up-wonka-for-your-team">Install</a> ·
  <a href="https://github.com/moises-querol/wonka/blob/main/docs/GUIDE.md">User guide</a> ·
  <a href="https://github.com/moises-querol/wonka/blob/main/docs/FAQ.md">FAQ</a> ·
  <a href="#get-help">Get help</a>
</p>

## Why Wonka

Coding agents write code fast, but someone still has to prompt them, check the
result, and chase failed checks and review comments. Wonka does that work from
the issues your team already writes, so people spend their time on what to
build and on the final review.

## Quick start

On Linux or macOS, with a model provider's API key:

```bash
# Install Wonka and the tools it needs, then answer the setup questions
curl -fsSL https://raw.githubusercontent.com/moises-querol/wonka/main/install.sh | bash

wonka doctor https://github.com/<owner>/<repository>                  # check the setup and access
wonka plan https://github.com/<owner>/<repository>/issues/<number>    # write a plan and read it
wonka apply https://github.com/<owner>/<repository>/issues/<number>   # carry it out and open a pull request
```

[Set up Wonka for your team](#set-up-wonka-for-your-team) explains each step,
and how to have Wonka pick up labelled issues by itself. If your team already
runs Wonka, skip the install and label an issue, as the next section says.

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
   review once it is green.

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

- **Plans before it codes.** Each plan has acceptance criteria, and a separate
  review checks the code against them. Steps only you can do are listed in the
  pull request.
- **Sees the pull request through.** It runs the repository's tests, then
  answers review comments and fixes failed CI checks and conflicts. Work it
  cannot finish becomes a draft that lists what is unmet. With `[github]
  auto_merge` set, it merges small work itself.
- **Installs only what is approved.** Wonka adds the Python and Node packages an
  issue needs, at once when each passes its checks for malware, vulnerabilities, and
  age. Otherwise its status comment says what failed, and you comment
  `/wonka allow <name>...` to accept it. Packages of other languages it lists
  for you to add.
- **Splits large issues**, even across repositories, into sub-issues it works
  on, and files problems it cannot solve as `bug` or `question` issues.
- **Follows your rules and learns your repository**, from `AGENTS.md`,
  `CONTRIBUTING.md`, and your Agent Skills, and from mistakes caught in review,
  which become lessons for later issues.
- **Keeps costs in view.** You pick a model for each job, see the tokens each
  issue used, estimate a milestone before it starts, and can set a daily token
  limit for each repository.
- **Keeps little.** It deletes an issue's clone when the issue finishes and its
  records 30 days later, and `[retention]` can shorten that. Only its lessons,
  its token usage, and the history estimates read stay.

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
needs Podman and passt. The database and settings stay in the host's `~/.wonka`,
which you mount into the container, so they survive upgrades. The user guide's
"In a container" section runs it.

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

While it runs, `wonka status` lists its step.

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
| `wonka setup` | Asks for your settings and writes the config |
| `wonka doctor [<url>]` | Checks the setup, and access to a repository |
| `wonka plan <issue-url>` | Writes and prints an issue's plan |
| `wonka apply <issue-url>` | Carries out the plan, or follows up on its pull request |
| `wonka work [<owner>/<repository>]` | Takes the next action on every issue labelled `wonka` |
| `wonka serve` | Acts on GitHub webhooks as they arrive |
| `wonka estimate <owner>/<repository>` | Estimates the tokens and finish date of the open work |
| `wonka status` | Lists the issues in progress, with their pull requests and tokens, and when `work` last finished a pass |
| `wonka usage` | Shows the tokens used per day, hour, model, role, or issue, and what is left of the daily limit |
| `wonka log <issue-url>` | Prints an issue's log as JSON |
| `wonka lessons <owner>/<repository>` | Prints the lessons learned on a repository |
| `wonka clean` | Deletes what finished issues leave behind |
| `wonka sandbox <issue>` | Opens an issue's clone in its container |
| `wonka db <action>` | Shows, upgrades, or downgrades the database's schema |

`wonka <command> --help` lists a command's options, and the user guide explains
them. Add `--debug` to any command for the full log, and run `wonka --version` to
see which version is installed.

## Use Wonka's skills in your own agent

Wonka's skills, such as filing a bug for later, starting a project in a
repository Wonka can reach, turning a project idea into milestones of
issues for Wonka, or handing issues to Wonka, steering and following its work,
work in Claude Code, Codex, Gemini CLI, Kimi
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
