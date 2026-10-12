# Wonka

Wonka turns a local design document into an implementation plan and can apply
that plan to a local repository through a LangChain agent.

## Setup

Requirements: Python 3.11+ and [uv](https://docs.astral.sh/uv/).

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

Optional settings are documented in `.env.example`. `WONKA_MAX_ITERATIONS` is
the maximum number of model decisions during one implementation run; file and
pytest tool calls do not count against it. Wonka reads `.env` from the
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

- `implement` is agentic, so choose a model that supports tool calling (for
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

Create a plan from a design document. The repository defaults to the current
directory.

```bash
uv run wonka plan hld.md --repository /path/to/repository
```

Wonka prints the path to a temporary `plan.md` file. Its neighbouring
`repository.txt` stores the resolved repository path. Review or edit the plan
before applying it.

Apply a plan:

```bash
uv run wonka implement /tmp/wonka-<id>/plan.md
```

Override the repository recorded next to the plan when needed:

```bash
uv run wonka implement /tmp/wonka-<id>/plan.md \
  --repository /path/to/repository
```

The implementation agent can list, read, and write files inside the selected
repository and run pytest commands. Its tools cannot access `.env`, `.git`,
`.venv`, cache, or dependency directories, and they accept no command other
than pytest (`uv run pytest` is run as plain pytest, never through `uv`).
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

## Self-modification

Run a separately installed copy of Wonka against this checkout. That keeps the
running CLI isolated from the source files it edits.

```bash
cd /path/to/Wonka
uv tool install --force --from . wonka
uv sync

wonka plan hld.md --repository /path/to/Wonka
wonka implement /tmp/wonka-<id>/plan.md \
  --repository /path/to/Wonka
```

The target checkout's `.venv/bin/python` is used for pytest when it exists, so
tests import the code that the agent has just changed. Wonka reads `.env` from
the directory you run it in, so run the installed `wonka` from the checkout.
Reinstall the tool when you want future runner invocations to include the
checkout's latest changes.

## Development

```bash
uv run ruff check src/ tests/
uv run pytest
```
