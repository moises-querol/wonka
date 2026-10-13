# Wonka

Wonka turns a GitHub issue into an implementation plan and can apply that plan
to a clone of the issue's repository. Both steps are LangChain agents working
on the clone.

## Setup

Requirements: Python 3.11+, [uv](https://docs.astral.sh/uv/), git, and the
[GitHub CLI](https://cli.github.com/) (`gh`).

```bash
uv sync
cp .env.example .env
```

Set `WONKA_MODEL` and the matching provider key in `.env`: `OPENAI_API_KEY` for
OpenAI models, `ANTHROPIC_API_KEY` for Claude models (a model name beginning
with `claude`), or `MIMO_API_KEY` for Xiaomi MiMo models (a model name beginning
with `mimo-`). Choose a model available to that provider account. If
`WONKA_MODEL` is unset or empty it defaults to `gpt-5.6-Terra`; empty optional
settings fall back to their defaults.

Wonka reads issues and clones repositories through `gh`. Set `GH_TOKEN` in
`.env` to a GitHub token, or sign in once with `gh auth login`. A fine-grained
token needs read access to issues and read and write access to contents and
pull requests on the repositories you work on. Wonka never writes the token to
a clone's configuration.

Optional settings are documented in `.env.example`. `WONKA_MAX_ITERATIONS` is
the maximum number of model decisions during one `plan` or `implement` run;
file and pytest tool calls do not count against it. Wonka reads `.env` from the
directory you run it in, or the nearest parent directory that has one.

### Local models with Ollama

Prefix the model name with `ollama:` to use a model served by a local
[Ollama](https://ollama.com) instance. No API key is needed.

```bash
ollama pull qwen3
# in .env
WONKA_MODEL=ollama:qwen3
WONKA_MODEL_TIMEOUT_SECONDS=600
WONKA_MAX_ITERATIONS=20
```

Wonka talks to Ollama's OpenAI-compatible endpoint at
`http://localhost:11434/v1`; set `OLLAMA_BASE_URL` to use another host. Notes:

- Both commands are agentic, so choose a model that supports tool calling (for
  example qwen3, llama3.1, or gpt-oss).
- Ollama's default context window is small and silently truncates long
  prompts. Raise it on the server, for example
  `OLLAMA_CONTEXT_LENGTH=32768 ollama serve`.
- Local models are slower and take more steps, so raise
  `WONKA_MODEL_TIMEOUT_SECONDS` and `WONKA_MAX_ITERATIONS` as shown above.
  Models without reasoning support may ignore `WONKA_REASONING_EFFORT`.

Run the CLI without installing it globally:

```bash
uv run wonka --help
```

## Commands

Create a plan from a GitHub issue:

```bash
uv run wonka plan https://github.com/<owner>/<repository>/issues/<number>
```

Wonka reads the issue's title, description, and comments and clones the
repository. A planning agent then explores the clone, with tools that can only
list and read files, and writes the plan. Wonka prints the path to the
generated `plan.md`. Only comments from the repository's owners, members, and
collaborators are passed to the model. Review or edit the plan before applying
it. Running `plan` again replaces the plan.

Apply a plan:

```bash
uv run wonka implement ~/.wonka/workspace/<owner>/<repository>/<number>/plan.md
```

The plan is applied to the clone next to it. Pass `--repository` to apply it to
another local folder instead.

The implementation agent can list, read, and write files inside the selected
repository and run pytest commands. Neither agent's tools can access `.env`, `.git`,
`.venv`, cache, or dependency directories, and the implementation agent's
accept no command other than pytest (`uv run pytest` is run as plain pytest, never through `uv`).
Wonka always runs the full pytest suite after the agent finishes; it reports
success only when that final test run passes.

These limits apply to the agent's tools, not to the code it writes. Pytest
executes the tests and `conftest.py` files the agent creates with your
permissions and no sandbox, so only apply plans you have reviewed.

Each implementation run writes aggregated model token usage to `usage.json`
next to its `plan.md`. It is overwritten when the same plan is run again. The
file groups input, output, cached, and reasoning-token details by model when
the provider reports them. The agent's closing report (files changed, tests
run, and deviations from the plan) is saved as `report.md` in the same folder
when the agent finishes.

## Workspace

Every issue gets its own folder, so several issues of the same repository can
be worked on at the same time:

```text
~/.wonka/workspace/<owner>/<repository>/<number>/
  repo/       # this issue's own clone
  plan.md     # the plan written by `wonka plan`
  log.json    # the issue, its status, planning token usage, and run history
```

Set `WONKA_WORKSPACE` to keep the folders somewhere else. Clones fetch file
contents on demand, so they are quick to create. When `plan` finds an existing
clone it updates it if it is still on the default branch, and leaves it
untouched otherwise.

## Development

```bash
uv run ruff check src/ tests/
uv run pytest
```
