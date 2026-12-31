<p align="center">
  <img src="https://raw.githubusercontent.com/moises-querol/wonka/main/assets/wonka.png" alt="Wonka logo: a gold top hat with a W" width="240">
</p>

<h1 align="center">Wonka</h1>

<p align="center">
  <a href="https://github.com/moises-querol/wonka/actions/workflows/ci.yml"><img src="https://github.com/moises-querol/wonka/actions/workflows/ci.yml/badge.svg" alt="CI"></a>
  <img src="https://img.shields.io/badge/python-3.11%2B-blue" alt="Python 3.11+">
  <a href="https://github.com/moises-querol/wonka/blob/main/LICENSE"><img src="https://img.shields.io/badge/license-Apache%202.0-blue" alt="Apache 2.0 License"></a>
  <a href="https://ko-fi.com/m__s_s"><img src="https://img.shields.io/badge/Ko--fi-support-FF5E5B?logo=ko-fi&logoColor=white" alt="Ko-fi"></a>
</p>

Wonka turns your issues into reviewed pull requests. It works with GitHub
today, behind a forge interface another code host can implement. Label an
issue, and it **plans the work**, **writes the code and tests**, and **opens a
pull request** for you to review.

<p align="center">
  <a href="#quick-start">Quick start</a> ·
  <a href="#what-you-need">Requirements</a> ·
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

One person installs Wonka, on a Linux or macOS machine, and runs it for the
whole team. If yours already runs it, skip to
[Use Wonka on your team](#use-wonka-on-your-team). Check
[what you need](#what-you-need) first.

1. **Install Wonka.** The installer adds the tools that are missing, installs
   the latest release, then starts `wonka setup`. Run it again to upgrade to
   the latest release.

   ```bash
   curl -fsSL https://raw.githubusercontent.com/moises-querol/wonka/main/install.sh | bash
   ```

2. **Answer the setup questions:** your GitHub login, your model and its key,
   how pull requests open, the repositories to create the issue label on, and
   whether systemd keeps Wonka running, which you can leave for later.
   Every role runs that model; profiles let plan, review, and the others
   run different ones, and setup says where they go.
   To change an answer later, run setup again:

   ```bash
   wonka setup
   ```

3. **Check that Wonka can reach your repository.** A `[FAIL]` line says what
   to fix.

   ```bash
   wonka doctor <owner>/<repository>
   ```

4. **Plan one issue.** Wonka prints the plan and changes nothing on the code
   host. To change the plan, run `wonka plan --edit
   <owner>/<repository>#<number>`.

   ```bash
   wonka plan <owner>/<repository>#<number>
   ```

5. **Carry out the plan.** This takes a few minutes and ends with the URL of
   the pull request. After you review it, run the same command again to have
   Wonka address your comments.

   ```bash
   wonka apply <owner>/<repository>#<number>
   ```

Once that works, [keep Wonka running](#keep-wonka-running) so it picks up
labelled issues by itself.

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
  review checks the code against them. An issue too large for one pull request
  is split into sub-issues.
- **Sees the pull request through.** It runs the repository's tests,
  type-checks its TypeScript, answers review comments, and fixes failed CI
  checks and conflicts. Work it cannot finish becomes a draft that lists what
  is unmet, checked again when you push a fix.
- **Follows your rules and learns your repository**, from `AGENTS.md`,
  `CONTRIBUTING.md`, and your Agent Skills, and from mistakes caught in review,
  which become lessons for later issues.
- **Leaves you in control.** You pick the models, see the tokens each issue
  used, and can set a daily limit for each repository. New packages are checked
  for malware, vulnerabilities, and age, and one that fails waits for your
  approval.

## What you need

- A **repository on a supported code host**, GitHub today (github.com or a
  GitHub Enterprise host), whose tests and type checks pass. Wonka detects
  Python from a committed `uv.lock` that includes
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
  [passt](https://passt.top/). The installer adds the missing ones
  with apt, dnf, or Homebrew, and Python 3.11 or later when the system has none.

Wonka runs the repository's own code, in every language, in a disposable
Podman container of its toolchain's image, never on its machine. The user
guide's safety rules say what the container can reach.

## Keep Wonka running

`wonka work` takes the next action on every open issue labelled `wonka`, and
on the sub-issues it filed for them: it plans and implements new issues, and
follows up on pull requests. Once a day it also deletes what finished issues
leave behind. `wonka serve` acts on the code host's webhooks as they
arrive. Try a pass by hand:

```bash
wonka work <owner>/<repository>
```

To keep both running on a machine that stays on, run `wonka setup` again and
choose what systemd runs. The user guide covers a server, cron, webhooks,
spending caps, and running Wonka from its container image instead.
Give Wonka its own GitHub App or machine user, as the guide also explains:
GitHub does not let a token's owner approve the pull requests Wonka opens with
it.

## Commands

| Command | Short | What it does |
| --- | --- | --- |
| `wonka setup` | | Asks for your settings, writes the config, and can keep Wonka running with systemd |
| `wonka doctor [<owner>/<repository>]` | `-d` | Checks the setup, and access to a repository |
| `wonka plan <owner>/<repository>#<number>` | `-p` | Writes and prints an issue's plan |
| `wonka apply <owner>/<repository>#<number>` | `-a` | Carries out the plan, or follows up on its pull request |
| `wonka work [<owner>/<repository>]` | `-w` | Takes the next action on every issue labelled `wonka` |
| `wonka status [<owner>/<repository>#<number>]` | `-s` | Lists the issues in progress, with their pull requests and tokens, or prints one issue's log |
| `wonka usage` | `-u` | Shows the tokens used today |

A short flag stands for its command, so `wonka -p acme/widgets#42` is
`wonka plan acme/widgets#42`. `wonka --help` lists the everyday commands, and
`wonka <command> --help` a command's options.
The [user guide](https://github.com/moises-querol/wonka/blob/main/docs/GUIDE.md)
explains every command, with the ones for token usage, the history of
finished issues, logs, lessons, cleaning up, and the database.

## Use Wonka's skills in your own agent

Wonka's skills, such as filing a bug for later, starting a project in a
repository Wonka can reach, turning a project idea into milestones of
issues for Wonka, handing issues to Wonka, steering and following its work,
or reviewing and merging its pull requests, work in Claude Code, Codex,
Gemini CLI, Kimi Code CLI, and other agents that read the open Agent Skills
format. Install them with any POSIX shell:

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
- [Roadmap](https://github.com/moises-querol/wonka-roadmap): what is planned
  next, and where to comment on it.
- [Contributing](https://github.com/moises-querol/wonka/blob/main/CONTRIBUTING.md):
  work on Wonka itself.

<p align="center">
  <a href="https://www.producthunt.com/products/wonka?embed=true&amp;utm_source=badge-featured&amp;utm_medium=badge&amp;utm_campaign=badge-wonka" target="_blank" rel="noopener noreferrer"><img src="https://api.producthunt.com/widgets/embed-image/v1/featured.svg?post_id=1377765&amp;theme=neutral&amp;t=1797991615542" alt="Wonka - Label a GitHub issue, get a tested pull request to review | Product Hunt" width="250" height="54"></a>
</p>

## License

Wonka is released under the [Apache License 2.0](https://github.com/moises-querol/wonka/blob/main/LICENSE).
