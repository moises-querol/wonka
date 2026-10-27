# Wonka

<p align="center">
  <img src="https://raw.githubusercontent.com/moises-querol/wonka/main/assets/wonka.png" alt="Wonka logo: a gold top hat with a W" width="300">
</p>

Wonka turns your GitHub issues into reviewed pull requests. Give it an issue,
and it plans the change, writes the code and tests, checks its own work, and
opens a pull request for you to review. When you leave comments or CI fails,
it comes back and fixes them.

## What Wonka does for you

- **Plans before it codes.** You get a written plan with acceptance criteria,
  which you can read, edit, or approve on the issue before any code is
  written.
- **Opens pull requests that pass.** Wonka runs the repository's tests and
  reviews its work against the plan, and opens the pull request only when both
  pass.
- **Follows up.** Run it again and it addresses your review comments, replying
  in each thread, fixes failed CI checks, and resolves conflicts with the
  branch the pull request targets.
- **Learns your repository.** Mistakes caught in review become lessons that
  later issues of the same repository follow.
- **Follows your rules.** It reads `AGENTS.md`, `CONTRIBUTING.md`, and similar
  files, and writes code, tests, docs, and commit messages the way they ask.
- **Runs on its own.** Label issues `wonka` and Wonka works through all of
  them, from cron or as GitHub events arrive. You approve each plan with a
  comment on the issue.

## What you need

- A **repository on github.com** that uses **Python, uv, and pytest**: it has a
  committed `uv.lock` that includes pytest, and its tests pass. You need push
  access to it; forks and GitHub Enterprise are not supported.
- An **API key** for a model provider: Anthropic, OpenAI, Moonshot AI (Kimi),
  DeepSeek, or Xiaomi MiMo. A local [Ollama](https://ollama.com) model works too.
- Linux or macOS, with [git](https://git-scm.com/downloads), the
  [GitHub CLI](https://cli.github.com/) (`gh`), and
  [uv](https://docs.astral.sh/uv/getting-started/installation/). Install them
  yourself; the `wonka-factory` package does not.

Wonka runs the repository's tests on your machine, so use it only on
repositories and issues you trust.

## Install

```bash
uv tool install wonka-factory
```

This installs the `wonka` command; check it worked with `wonka --version`.
Update it later with `uv tool upgrade wonka-factory`. Wonka needs Python 3.11
or later, which uv provides when the system has none.

Wonka reads secrets from a `.env` file in the folder you run it in, or the
nearest parent folder. Start from the template, in that folder:

```bash
curl -fsSL -o .env https://raw.githubusercontent.com/moises-querol/wonka/main/.env.example
```

Settings live in `~/.wonka/config.toml`; the
[example config](https://github.com/moises-querol/wonka/blob/main/config.example.toml) lists every one with
its default.

## Set up

**1. Choose a model.** Name it in `~/.wonka/config.toml`:

```toml
[roles]
default = "anthropic:claude-opus-5-5"
```

and put its provider's key in `.env`:

```bash
ANTHROPIC_API_KEY=sk-ant-...
```

Other providers work the same way, with `OPENAI_API_KEY`, `MOONSHOT_API_KEY`,
`DEEPSEEK_API_KEY`, or `MIMO_API_KEY`. Wonka reads `.env` from the folder you run it in or the
nearest parent folder, so run it from the folder that holds `.env`.

**2. Sign in to GitHub.**

```bash
gh auth login
```

Or set `GH_TOKEN` in `.env` to a classic token with the `repo` scope.

## Your first issue

Pick an issue that asks for one focused change, small enough to review in one
sitting.

**1. Plan it.**

```bash
wonka plan https://github.com/<owner>/<repository>/issues/<number>
```

Wonka reads the issue, clones the repository, and prints the path of the
plan, such as `~/.wonka/workspace/<owner>/<repository>/<number>/plan.md`.
Read it, and edit anything you would do differently.

**2. Implement it.**

```bash
wonka implement ~/.wonka/workspace/<owner>/<repository>/<number>/plan.md
```

Wonka writes the code on a `wonka/<number>-…` branch, runs the tests, reviews
the work, and prints the URL of the draft pull request it opened. This takes a
few minutes, and it prints each step as it starts.

**3. Review it.** Read the pull request on GitHub and leave comments as you
would for a colleague. Then run the same `implement` command again: Wonka
addresses the comments, fixes failed CI checks, and marks the pull request
ready for review once its checks pass.

That's the whole loop. When you trust it with your issues, label them `wonka`
and let it take them all:

```bash
wonka work <owner>/<repository>
```

Wonka plans each new issue and keeps a status comment on it showing the plan.
Comment `/wonka apply` to have the plan implemented, or `/wonka plan
<guidance>` to have it planned again; the next `work` call acts on it. The
`work` command honors GitHub issue dependencies.

## Commands

| Command | What it does |
| --- | --- |
| `wonka plan <issue-url>` | Writes the plan for an issue |
| `wonka implement <plan.md>` | Implements a plan, or follows up on its pull request |
| `wonka work <owner>/<repository>` | Takes the next step of every open issue labelled `wonka`: plans it, implements it once approved, and follows up |
| `wonka serve` | Acts on GitHub webhook deliveries as they arrive, taking the next step of each issue they concern |
| `wonka status` | Lists the issues Wonka has worked on and how each stands |
| `wonka clean` | Deletes the clones of issues whose pull request is merged or closed, keeping their logs |
| `wonka doctor [issue-or-repository-url] [--models]` | Checks local setup and repository access without cloning or running repository code |

Add `--debug` to any command for the full log, and run `wonka --version` to
see which version is installed.

## Learn more

- [User guide](https://moises-querol.github.io/wonka/GUIDE/): roles and
  settings, lessons, running unattended, other providers, a GitHub App,
  safety, and what to do when something goes wrong.
- [Design](https://moises-querol.github.io/wonka/DESIGN/): how Wonka works
  inside, for contributors.

## Development

Work from a checkout:

```bash
git clone https://github.com/moises-querol/wonka.git
cd wonka
make install
```

`make install` checks for git, the GitHub CLI, make, curl, and uv, installs
what is missing with apt, dnf, or Homebrew (without make, run
`./install.sh`), installs the checkout's `wonka` command, and creates `.env`
and `~/.wonka/config.toml` from their templates when missing. `make
reinstall` replaces the installed command with the checkout's current code,
and `make update` pulls the latest code first.

```bash
make test       # uv run pytest -n auto
make lint       # Ruff check and format check, then pyright, changing nothing
make tf-check   # check the Terraform files without AWS credentials
make docs       # build the documentation site, failing on broken links
```

`uv run` creates and updates the development environment by itself, so tests
and lint need no install step. Use `uv run wonka` to run the checkout's code
directly instead of the installed command.

Issues and pull requests use the templates in `.github/`, and commit and pull
request titles follow the Conventional Commits summary in `AGENTS.md`.

## License

Wonka is released under the [MIT License](https://github.com/moises-querol/wonka/blob/main/LICENSE).
