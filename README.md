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
and it **plans the work**, **writes the code and tests**, and **opens a pull
request** for you to review.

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
config.

Comment `/wonka cancel` to stop work on an issue, and `/wonka help` to list
the commands. An issue labelled `wk-stuck` needs a person: its status comment
says why. A repository that reaches its daily token limit starts no more work
until the next UTC day, and carries on by itself then, as the user guide's
`[budget]` setting says. A `wk-base-broken` issue marks a failed check on the
base branch, not on one of your issues.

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
- Linux or macOS, with [git](https://git-scm.com/downloads), the
  [GitHub CLI](https://cli.github.com/) (`gh`),
  [uv](https://docs.astral.sh/uv/getting-started/installation/),
  [Podman](https://podman.io/docs/installation), and
  [passt](https://passt.top/).

Wonka runs the repository's own code, in every language, in a disposable
Podman container of its toolchain's image, never on its machine. The user
guide's safety rules say what the container can reach.

### Install and set up

```bash
uv tool install git+https://github.com/moises-querol/wonka
wonka setup
```

`wonka setup` asks for the GitHub login, your model and its key, how pull
requests open, and the repositories to create the issue label on, then checks
the result. Wonka needs Python 3.11 or later, which uv provides when the system
has none. Update it with `uv tool upgrade wonka-factory`.

Each release is also published as a container image,
`ghcr.io/moises-querol/wonka`, with git, `gh`, and uv inside, so the host only
needs Podman and passt. The user guide's "In a container" section runs it.

### Turn it on for the team

`wonka work` takes the next action on every open issue labelled `wonka`, and
on the sub-issues it filed for them: it plans and implements new issues, and
follows up on pull requests. `wonka serve` acts on GitHub webhooks as they arrive. Try it once by
hand:

```bash
wonka work <owner>/<repository>
```

To keep both running, the repository ships systemd user units in `deploy/`;
the user guide installs them on a server and covers cron instead, webhooks,
and spending caps. Give Wonka its own GitHub App or machine user, as it also
explains: GitHub does not let a token's owner approve the pull requests Wonka
opens with it.

### Check it on one issue

To try Wonka before the whole team uses it, take one issue through by hand:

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

### Commands

| Command | What it does |
| --- | --- |
| `wonka setup` | Guided first run: writes `~/.wonka/config.toml` and `~/.wonka/.env` |
| `wonka doctor [<url>]` | Checks the setup and repository access, and prints the settings a repository's `.wonka.yaml` resolves to |
| `wonka plan <issue-url>` | Writes the plan for an issue |
| `wonka apply <plan.md>` | Carries out a plan, or follows up on its pull request |
| `wonka work [--workers N] [--yolo] [<owner>/<repository>]` | Takes the next action on every open issue labelled `wonka` and the sub-issues it filed for them, up to `N` at once; `--yolo` merges every green pull request |
| `wonka serve` | Acts on GitHub webhook deliveries as they arrive, keeps the ones it accepted across a restart, and lets running actions finish when stopped |
| `wonka status [--all]` | Lists the issues Wonka is working on, with their status, pull request, last update, and tokens; `--all` adds finished ones |
| `wonka clean` | Deletes the clones of issues whose pull request is merged or closed, and the sandbox containers a killed run left behind, and pulls the toolchain images again |
| `wonka sandbox <issue> [--folder <folder>] [-- <command>]` | Opens an issue's clone in its Podman container, with a shell or to run a command; `--folder` picks a folder's toolchain; changes are lost on exit unless you add `--write` |

Add `--debug` to any command for the full log, and run `wonka --version` to
see which version is installed.

## What Wonka does for you

- **Plans before it codes.** It writes a plan with acceptance criteria, then
  implements it and checks the code against them. Steps only you can do, such
  as changing a CI workflow, are listed in the pull request for you.
- **Opens pull requests that pass.** Wonka runs the repository's tests and
  reviews its work against the plan, and opens the pull request once both pass.
  Work it cannot finish becomes a draft that lists what is still unmet.
- **Follows up.** It addresses your review comments, replying in each thread,
  updates the plan's acceptance criteria when you overrule one,
  fixes failed CI checks, and resolves conflicts with the branch the pull
  request targets.
- **Splits large issues.** An issue that needs several pull requests, such as
  one across repositories, becomes sub-issues that Wonka files, works on, and
  lists on the issue, which it closes once they are all closed. Their pull
  requests share the issue's branch name and link one another.
- **Files what it cannot solve.** A problem outside the plan, a question
  only you can answer, or anything you ask in a comment to track for later
  becomes a `bug` or `question` issue, linked from the pull request.
- **Merges the smallest work itself.** With `[github] auto_merge` set, it
  squash-merges its own small pull requests, or any size with `--yolo`,
  once their checks and commit statuses pass; without CI, once its last run
  finished cleanly on the latest commit. Where the base branch requires a
  merge queue, it adds them to the queue instead, and fixes and requeues
  what the queue takes out.
- **Asks for proof of a read.** With `[github] read_check` on, it hides a word
  in its review comments and keeps the pull request a draft until a reviewer
  replies with it.
- **Learns your repository.** Mistakes caught in review, and what blocked
  work that you finished by hand, become lessons that later issues follow
  when they change the same repository.
- **Follows your rules.** It reads `AGENTS.md`, `CONTRIBUTING.md`, and similar
  files, and writes code, tests, docs, and commit messages the way they ask.
  Its agents also use the Agent Skills in `.agents/skills/` or
  `.claude/skills/`, and may run the commands their `allowed-tools` permit.
- **Picks a model for each job.** Planning, coding, review, and the small
  tasks such as commit messages can each run on their own model and provider,
  so a strong model plans while a cheaper one writes commit messages.
- **Shows what each issue cost.** Wonka records the tokens of every model
  request, by model, so you can work out what an issue cost and compare
  combinations to find the most economical one that still does the job.
- **Keeps a budget.** An optional daily limit caps the tokens issues changing
  one repository may spend in a UTC day. Work stops at the next round
  boundary, and the first call of the next UTC day goes on by itself.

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

## Learn more

- [User guide](https://github.com/moises-querol/wonka/blob/main/docs/GUIDE.md):
  every command and setting, lessons, running unattended, other providers, a
  GitHub App, and safety.
- [FAQ](https://github.com/moises-querol/wonka/blob/main/docs/FAQ.md): what
  to do when something goes wrong.
- [Architecture](https://github.com/moises-querol/wonka/blob/main/docs/ARCHITECTURE.md):
  how Wonka works inside.
- [Contributing](https://github.com/moises-querol/wonka/blob/main/CONTRIBUTING.md):
  work on Wonka itself.
- [Security policy](https://github.com/moises-querol/wonka/blob/main/SECURITY.md):
  how to report a vulnerability.

## License

Wonka is released under the [MIT License](https://github.com/moises-querol/wonka/blob/main/LICENSE).
