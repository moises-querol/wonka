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
the maximum number of model decisions one agent may take: the planning agent,
and each implementation and review agent of an `implement` round. File and
pytest tool calls do not count against it. `WONKA_MAX_ROUNDS` is the number of
rounds one `implement` call may take. Set `WONKA_REVIEW_MODEL` to review with a
different model than the one that writes the code; its provider key is then
required too. Wonka reads `.env` from the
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

Implement a plan:

```bash
uv run wonka implement ~/.wonka/workspace/<owner>/<repository>/<number>/plan.md
```

`implement` works in the clone next to the plan and does the following:

1. Switches to the issue's branch, named `<number>-<title>` (for example
   `42-add-git-support`). An existing branch for the issue is reused and
   pulled. The branch is rebased onto the default branch; if that conflicts,
   Wonka stops and asks you to resolve it in the clone.
2. Runs `uv sync` when the clone has a `uv.lock` and no `.venv` yet.
3. Works in rounds, up to `WONKA_MAX_ROUNDS` (default 3). In each round the
   implementation agent changes the code, Wonka runs the full pytest suite, and
   a separate review agent checks the changes against every acceptance
   criterion in the plan. Failing tests or unmet criteria start the next round.
   Every agent receives the audit log of the earlier rounds and runs, so it
   knows what was already done and what failed.
4. When the tests pass and every criterion is met, commits, pushes the branch,
   and opens a draft pull request. The description follows the repository's
   pull request template when it has one, and the commit and title follow
   Conventional Commits. Wonka prints the pull request URL.

If the rounds run out, Wonka exits with an error and pushes nothing. The
changes stay in the clone.

### Calling `implement` again

`implement` continues from where the issue stands instead of starting over:

| Situation | What happens |
| --- | --- |
| The previous call failed or was interrupted | Continues from the clone with the remaining test failures and unmet criteria |
| The pull request is open and nothing changed | Prints the pull request URL and makes no model call |
| The pull request has new or edited review comments | Checks every comment; addresses those that ask for something, pushes, and posts one short reply. Comments that ask for nothing, such as an approval, are checked off without a run |
| You edited `plan.md` | Applies the plan again on top of the existing work |

Only comments from the repository's owners, members, and collaborators are
read. Two `implement` calls cannot work on the same issue at once, but
different issues can run in parallel.

### What the agents can do

The planning and review agents can only list and read files. The
implementation agent can also write files and run pytest commands (`uv run
pytest` is run as plain pytest, never through `uv`). None of them can reach
`.env`, `.git`, `.venv`, cache, or dependency directories, and the
implementation agent cannot write workflow files under `.github/workflows`.
Git and GitHub operations are done by Wonka, never by an agent.

These limits apply to the agents' tools, not to the code they write. Pytest
and `uv sync` execute the cloned repository's code with your permissions and
no sandbox. Wonka removes credentials from their environment (variables ending
in `_TOKEN`, `_API_KEY`, `_SECRET`, or `_PASSWORD`), but files in your home
folder, such as a stored `gh` login, remain readable. Prefer `GH_TOKEN` over
`gh auth login`, and only run Wonka on repositories and issues you trust.

Target repositories must be Python projects tested with pytest.

## Workspace

Every issue gets its own folder, so several issues of the same repository can
be worked on at the same time:

```text
~/.wonka/workspace/<owner>/<repository>/<number>/
  repo/       # this issue's own clone, on this issue's branch
  plan.md     # the plan written by `wonka plan`
  log.json    # the issue's current state and the history of every run
  report.md   # the implementation agent's latest report
```

Set `WONKA_WORKSPACE` to keep the folders somewhere else. Clones fetch file
contents on demand, so they are quick to create. When `plan` finds an existing
clone it updates it if it is still on the default branch, and leaves it
untouched otherwise.

`log.json` is rewritten after every agent step, so it shows what an ongoing
run is doing. Its top level holds the current state: `status` (`planned`,
`implementing`, `testing`, `reviewing`, `publishing`, `failed`, or `pr_open`),
the branch, the pull request, the verdict on each acceptance criterion, and the
review comments already addressed. `runs` lists every `implement` call with
its rounds: why each round ran, a summary of the agent's tool calls, token
usage, the test result, and the review result.

## Development

```bash
uv run ruff check src/ tests/
uv run pytest
```
