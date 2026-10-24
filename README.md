# Wonka

<p align="center">
  <img src="assets/wonka.png" alt="Wonka logo: a gold top hat with a W" width="300">
</p>

Wonka turns your GitHub issues into reviewed pull requests. Give it an issue,
and it plans the change, writes the code and tests, checks its own work, and
opens a pull request for you to review. When you leave comments or CI fails,
it comes back and fixes them.

## What Wonka does for you

- **Plans before it codes.** You get a written plan with acceptance criteria,
  which you can read and edit before any code is written.
- **Opens pull requests that pass.** Wonka runs the repository's tests and
  reviews its work against the plan, and opens the pull request only when both
  pass.
- **Follows up.** Run it again and it addresses your review comments, fixes
  failed CI checks, and resolves conflicts with the default branch.
- **Learns your repository.** Mistakes caught in review become lessons that
  later issues of the same repository follow.
- **Follows your rules.** It reads `AGENTS.md`, `CONTRIBUTING.md`, and similar
  files, and writes code, tests, docs, and commit messages the way they ask.
- **Runs on its own.** Label issues `wonka` and one command works through all
  of them, for example every ten minutes from cron.

## What you need

- A **repository on github.com** that uses **Python, uv, and pytest**: it has a
  committed `uv.lock` that includes pytest, and its tests pass. You need push
  access to it.
- An **API key** for a model provider: Anthropic, OpenAI, Moonshot AI (Kimi),
  or Xiaomi MiMo. A local [Ollama](https://ollama.com) model works too.
- Linux or macOS. The installer sets up git, the GitHub CLI, and uv for you.

Wonka runs the repository's tests on your machine, so use it only on
repositories and issues you trust. See [Safety](docs/GUIDE.md#safety).

## Install

```bash
git clone https://github.com/moises-querol/wonka.git
cd wonka
make install
```

This installs the `wonka` command and creates two files for you to fill in:
`.env` for secrets and `~/.wonka/config.toml` for settings. Check it worked
with `wonka --help`. To update later, run `make update`.

The installer checks for git, the GitHub CLI, make, curl, and uv, and installs
what is missing with apt, dnf, or Homebrew; without make, run `./install.sh`.
Wonka needs Python 3.11 or later, which uv provides when the system has none.

## Set up

**1. Choose a model.** Name it in `~/.wonka/config.toml`:

```toml
[default]
model = "anthropic:claude-opus-5-5"
```

and put its provider's key in `.env`:

```bash
ANTHROPIC_API_KEY=sk-ant-...
```

Other providers work the same way, with `OPENAI_API_KEY`, `MOONSHOT_API_KEY`,
or `MIMO_API_KEY`. Wonka reads `.env` from the folder you run it in or the
nearest parent folder, so run it from the Wonka checkout to start with.

**2. Sign in to GitHub.**

```bash
gh auth login
```

Or set `GH_TOKEN` in `.env` to a classic token with the `repo` scope. To give
Wonka an account of its own, set it up as a
[GitHub App](docs/GUIDE.md#give-wonka-its-own-identity).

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
few minutes; add `--debug` to watch each step.

**3. Review it.** Read the pull request on GitHub and leave comments as you
would for a colleague. Then run the same `implement` command again: Wonka
addresses the comments, fixes failed CI checks, and marks the pull request
ready for review once its checks pass.

That's the whole loop. When you trust it with your issues, label them `wonka`
and let it take them all:

```bash
wonka work <owner>/<repository>
```

## Spend tokens where they count

Each step of the work has its own role: `plan`, `implement`, `review`,
`commit`, and more. Give each role the model and reasoning effort it needs:
think hard where a mistake is expensive, and keep the busy or simple steps
cheap.

```toml
[roles.plan]
reasoning_effort = "high"    # a mistake in the plan repeats in every round

[roles.review]
reasoning_effort = "high"    # the gate before every pull request

[models.fast]
provider = "anthropic"
model = "claude-haiku-5-5"

[roles.commit]
model = "fast"               # a commit message needs no big model
```

Effort levels are the same for every provider, from `none` to `max`, and
Wonka translates them for each. See every role and setting in the
[user guide](docs/GUIDE.md#roles).

## See what an issue used

Wonka records the tokens of every agent step and model call in the issue's
`log.json`, by model. Add them up with:

```bash
jq '[.. | objects | select(has("input_tokens"))]
    | {input_tokens: (map(.input_tokens) | add), output_tokens: (map(.output_tokens) | add)}' \
  ~/.wonka/workspace/<owner>/<repository>/<number>/log.json
```

`wonka clean` keeps the logs, so this works after a pull request is merged.
What the numbers include is in [Token usage](docs/GUIDE.md#token-usage).

## Commands

| Command | What it does |
| --- | --- |
| `wonka plan <issue-url>` | Writes the plan for an issue |
| `wonka implement <plan.md>` | Implements a plan, or follows up on its pull request |
| `wonka work <owner>/<repository>` | Plans and implements every open issue labelled `wonka` |
| `wonka status` | Lists the issues Wonka has worked on and how each stands |
| `wonka clean` | Deletes the clones of issues whose pull request is merged or closed, keeping their logs |
| `wonka doctor [issue-or-repository-url] [--models]` | Checks local setup and repository access without cloning or running repository code |

Run `wonka doctor` on an affected issue or repository first when something
goes wrong. It reports `PASS`, `FAIL`, or `NOT VERIFIED` for each independent
check and exits 1 if any check fails. `--models` opts into live model requests,
which may incur cost. See [Doctor diagnostics](docs/GUIDE.md#diagnosing-setup-and-repository-access)
for the full checklist and flags.

Add `--debug` to `plan`, `implement`, `work`, or `doctor` to see every step as
it happens.

## Learn more

- [User guide](docs/GUIDE.md): every command and setting, lessons, running
  unattended, other model providers, GitHub access, safety, and
  [what to do when something goes wrong](docs/GUIDE.md#when-something-goes-wrong).
- [Design](docs/DESIGN.md): how Wonka works inside, for contributors.

## Development

```bash
make test       # uv run pytest -n auto
make lint       # Ruff check and format check, then pyright, changing nothing
make tf-check   # check the Terraform files without AWS credentials
```

`uv run` creates and updates the development environment by itself, so tests
and lint need no install step. Use `uv run wonka` to run the checkout's code
directly instead of the installed command.

Issues and pull requests use the templates in `.github/`, and commit and pull
request titles follow the Conventional Commits summary in `AGENTS.md`.

## License

Wonka is released under the [MIT License](LICENSE).
