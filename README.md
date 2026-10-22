# Wonka

<p align="center">
  <img src="assets/wonka-hat.png" alt="Wonka hat" width="300">
</p>

Wonka turns a GitHub issue into an implementation plan, implements that plan on
a branch of the issue's repository, and opens a draft pull request.

This file covers installing, configuring, and using Wonka. How it works inside
is described in [DESIGN.md](DESIGN.md).

## Before you start

Wonka works only on repositories that meet all of these:

- **Python, uv, and pytest.** The repository has a committed `uv.lock` whose
  environment includes pytest, and its tests pass on the default branch.
- **On github.com, and you can push to it.** Wonka pushes its branch to the
  issue's own repository. Contributing through a fork and GitHub Enterprise
  are not supported.
- **Trusted.** Wonka installs the repository's dependencies and runs its tests
  on your machine, with your permissions and no sandbox. Use it only on
  repositories and issues you trust; see [Safety](#safety).

Wonka works best on an issue that asks for one focused change, small enough
for a reviewer to read in one sitting. Its agents can read, write, move, and
delete files and run pytest and Ruff, and nothing else, so they cannot:

- install or upgrade dependencies;
- read or change `.env` files or other environment configuration;
- edit GitHub Actions workflows under `.github/workflows`;
- run other tools, such as a type checker or a build, or reach the network.

Plans leave such steps out. When a plan asks for one anyway, the agent does
the rest of the work and names what it left in its report, `report.md`.
Wonka reads only the comments of the repository's owners, members, and
collaborators.

## Quickstart

From nothing to a first pull request:

1. Install Wonka:

   ```bash
   git clone https://github.com/moises-querol/wonka.git
   cd wonka
   make install
   ```

2. Configure it. In the `.env` that `make install` created, set a model and
   its key, for example:

   ```bash
   WONKA_MODEL=claude-opus-5-5
   ANTHROPIC_API_KEY=sk-ant-...
   ```

   Then sign in to GitHub with `gh auth login`, or set `GH_TOKEN` in `.env`.
   Run Wonka from this folder, or copy `.env` to the folder you run it from.

3. Plan an issue of a repository that meets [Before you start](#before-you-start):

   ```bash
   wonka plan https://github.com/<owner>/<repository>/issues/<number>
   ```

   Wonka prints the path of `plan.md`. Read it and edit it until it says what
   you want, especially its `## Acceptance criteria`: the work is published
   only when every one of them is met.

4. Implement it:

   ```bash
   wonka implement --debug ~/.wonka/workspace/<owner>/<repository>/<number>/plan.md
   ```

   Wonka prints the URL of the draft pull request. Review it on GitHub. To
   have Wonka address your review comments or failed CI checks, run the same
   command again.

If a step stops with an error, see [When something goes wrong](#when-something-goes-wrong).

## Setup

Requirements: Python 3.11+, [uv](https://docs.astral.sh/uv/), git, and the
[GitHub CLI](https://cli.github.com/) (`gh`).

```bash
make install
wonka --help
```

`make install` runs `./install.sh`, which first checks for git, `gh`, make,
curl, and uv and installs the missing ones with apt, dnf, or Homebrew. uv
downloads a suitable Python by itself when the system has none. On a machine
without make, run `./install.sh` directly.

It then installs `wonka` as a command for your user. It is a copy of the
code at that moment, so a run in progress is not affected by later edits to
the checkout. Run `make update` to pull the latest code and bring the command
up to date, or `make reinstall` to reinstall the checkout as it is.

It also creates `.env` from `.env.example` when there is none. An existing
`.env` is never overwritten.

Wonka reads `.env` from the directory you run it in, or the nearest parent
directory that has one. An empty value in `.env` counts as unset.

### Model

Set `WONKA_MODEL` and the key of its provider. Without a config file, the
provider follows from the model's name:

| Model name | Provider | Key |
| --- | --- | --- |
| Starts with `claude` | Anthropic | `ANTHROPIC_API_KEY` |
| Starts with `mimo-` | Xiaomi MiMo | `MIMO_API_KEY` |
| Starts with `ollama:` | Local Ollama | None |
| Anything else | OpenAI | `OPENAI_API_KEY` |

Choose a model that is available to that provider account.

#### Config file

To use any other server, such as OpenRouter, vLLM, LM Studio, LiteLLM, or a
company gateway, or to give models their own settings, describe them in
`~/.wonka/config.toml` (`WONKA_CONFIG`). Without the file, Wonka behaves as
the table above says.

```toml
[providers.openrouter]
api = "openai-chat"
base_url = "https://openrouter.ai/api/v1"
api_key_env = "OPENROUTER_API_KEY"

[providers.gpu-box]
api = "openai-chat"
base_url = "http://gpu-box:8000/v1"

[models.coder]
provider = "anthropic"
model = "claude-opus-5-5"
reasoning_effort = "high"

[models.local]
provider = "gpu-box"
model = "qwen3-coder"
reasoning_effort = false
timeout_seconds = 600

[default]
model = "coder"
```

A provider says where and how to connect:

- `api` is `openai-chat` (chat completions), `openai-responses` (the Responses
  API), or `anthropic`.
- `base_url` is the server's address. `openai-chat` requires it.
- `api_key_env` names the variable that holds the key; the key itself never
  goes in the file. It must end in `_KEY`, `_TOKEN`, or `_SECRET`, so the key
  is kept from the code of the repositories Wonka runs. Without it, the
  provider needs no key.
- `anthropic`, `openai`, `mimo`, and `ollama` are built in, as in the table
  above. A provider of the same name in the file replaces the built-in one.

A named model is a model on a provider. `provider` and `model` are required.
`reasoning_effort`, `timeout_seconds`, and `max_agent_steps` replace
`WONKA_REASONING_EFFORT`, `WONKA_MODEL_TIMEOUT_SECONDS`, and
`WONKA_MAX_AGENT_STEPS` for that model; `reasoning_effort = false` leaves the
field out of requests, for servers that reject it. A named model's name may not
contain `:`.

`WONKA_MODEL` and `WONKA_REVIEW_MODEL` take a named model (`WONKA_MODEL=local`)
or `<provider>:<model>` for any provider, such as
`openrouter:meta-llama/llama-3.3-70b-instruct`. A value is read as a named
model first, then as `<provider>:<model>`, and only then by the table above.
Only a prefix that names a provider is split off, so `ollama:qwen3:8b` works
and `ft:gpt-4o:acme::abc` still goes to OpenAI.

The model is chosen from `WONKA_MODEL`, then `[default]`, then
`gpt-5.6-Terra`. Inside the file, a model is a named model or
`<provider>:<model>` and is never guessed, so a typo is an error rather than a
request to OpenAI. Any problem with the file stops every command with an error
that names the file, before anything is cloned or any model is called.

#### Roles

Each agent has a role: `plan`, `implement`, `review`, `refactor`, `triage`
(which review comments ask for something), `pull_request` (its title and
description), and `reply` (the reply posted after addressing comments). These
are also the names of their [prompts](#prompts). A `[roles.<role>]` table
chooses the role's model and may change its settings:

```toml
[models.coder]
provider = "anthropic"
model = "claude-opus-5-5"
reasoning_effort = "medium"

[models.local]
provider = "ollama"
model = "qwen3-coder"
timeout_seconds = 600

[models.cheap]
provider = "anthropic"
model = "claude-haiku-5-5"

[default]
model = "coder"

[roles.plan]
reasoning_effort = "high"       # the default model, with more effort

[roles.review]
model = "local"
max_agent_steps = 60

[roles.triage]
model = "cheap"

[roles.reply]
model = "openai:gpt-5.6-Terra"
```

- `model` is a named model or `<provider>:<model>`. Without it, the role uses
  the default model: `WONKA_MODEL`, else `[default]`.
- `WONKA_REVIEW_MODEL`, when set, replaces the review role's model.
- `reasoning_effort`, `timeout_seconds`, and `max_agent_steps` are taken from
  the role, then from its model, then from the `WONKA_*` variable.
- `triage`, `pull_request`, and `reply` make one model call each and take no
  `max_agent_steps`.

`plan` checks the key of the plan role's model when it starts; `implement` and
`work` check the keys of every role's model. `log.json` records the model each
agent and model call used.

### GitHub

Wonka reads issues, clones, pushes, and opens pull requests through `gh`. Set
`GH_TOKEN` in `.env` to a GitHub token, or sign in once with `gh auth login`. A
fine-grained token needs read access to issues and read and write access to
contents and pull requests on the repositories you work on. To let Wonka fix
failed CI checks, it also needs read access to checks and Actions; without it
that step is skipped.

### Give Wonka its own identity

By default Wonka acts as the owner of the token, so its pull requests are
yours: GitHub will not let you approve them, does not notify you of them, and
shows its replies as yours. A GitHub App gives Wonka an account of its own,
`<app-slug>[bot]`, that you review and approve like anyone else.

1. Create the App by hand: on GitHub, open **Settings → Developer settings →
   GitHub Apps → New GitHub App** (for an organization, the organization's
   settings). Give it any name and homepage URL, turn **Webhook** off, and
   choose **Only on this account**. Grant these repository permissions:

   | Permission | Access |
   | --- | --- |
   | Contents | Read and write |
   | Issues | Read and write |
   | Pull requests | Read and write |
   | Checks | Read |
   | Actions | Read |

   GitHub may refuse a push whose rebase brought workflow changes in from the
   default branch unless the App also has **Workflows: Read and write**. Add it
   only if you hit that.
2. On the App's page, note its **App ID** and, under **Private keys**,
   generate a key. Store the downloaded `.pem` file outside any repository, for
   example in `~/.wonka/app.pem`, readable only by you (`chmod 600`).
3. Under **Install App**, install it on the repositories Wonka works on.
4. Set both variables, in `.env` or the environment:

   ```bash
   WONKA_APP_ID=123456
   WONKA_APP_KEY_FILE=~/.wonka/app.pem
   ```

With both set, every GitHub request and every clone, fetch, and push uses a
token of the App's installation, limited to the one repository and renewed
before it expires. `GH_TOKEN` and `gh auth login` are not used. Commits are
authored as `<app-slug>[bot]` and pull requests and replies are signed with that
name. Setting only one of the two, an unreadable key file, an ID and key that
do not match, or a repository the App is not installed on stops the command
before anything is cloned.

To require a review of Wonka's work, add a branch ruleset to the repository:
**Settings → Rules → Rulesets → New branch ruleset**, target the default
branch, and turn on **Require a pull request before merging** with at least one
required approval. You can then approve the App's pull requests yourself.

### Settings

| Setting | Default | Meaning |
| --- | --- | --- |
| `WONKA_CONFIG` | `~/.wonka/config.toml` | Config file of providers, models, and roles; see [Config file](#config-file). A missing file is an error only when this is set |
| `WONKA_MODEL` | `[default]` of the config file, else `gpt-5.6-Terra` | Model of every role without one of its own |
| `WONKA_REVIEW_MODEL` | The review role's model | Model that reviews the work; its provider key is required too |
| `WONKA_REASONING_EFFORT` | `medium` | Reasoning effort passed to models the config file sets none for |
| `WONKA_MAX_AGENT_STEPS` | `20` | Step limit of one agent, unless the config file sets one. A model decision is one step and running the tool calls it asked for is one more; the agent must finish before reaching the limit |
| `WONKA_MAX_ROUNDS` | `3` | Rounds of implementing, testing, and reviewing in one `implement` call |
| `WONKA_MODEL_TIMEOUT_SECONDS` | `120` | Time limit of one model request, unless the config file sets one |
| `WONKA_COMMAND_TIMEOUT_SECONDS` | `300` | Time limit of one pytest, git, or `uv sync` command |
| `WONKA_APP_ID` | Unset | ID of the GitHub App Wonka acts as; see [Give Wonka its own identity](#give-wonka-its-own-identity) |
| `WONKA_APP_KEY_FILE` | Unset | Path of that App's private key file; required with `WONKA_APP_ID` |
| `WONKA_LABEL` | `wonka` | Label that marks the issues `wonka work` takes on |
| `WONKA_PREFIX` | `wonka/` | Start of the names of Wonka's branches. Wonka only reuses branches under it |
| `WONKA_WORKSPACE` | `~/.wonka/workspace` | Folder that holds the issue folders |
| `WONKA_PROMPTS` | `~/.wonka/prompts` | Folder of prompt files that replace Wonka's own; see [Prompts](#prompts) |
| `OLLAMA_BASE_URL` | `http://localhost:11434/v1` | Address of the Ollama server |

### Prompts

Each agent follows a prompt packaged with Wonka. To change one, put a file of
the same name in `~/.wonka/prompts` (`WONKA_PROMPTS`); it replaces the packaged
prompt entirely, for every command that uses it:

| File | Used by |
| --- | --- |
| `security.md` | Every agent and model call: the security rules placed before each prompt |
| `plan.md` | `plan`: the agent that writes the plan |
| `implement.md` | `implement`: the agent that writes the code |
| `review.md` | `implement`: the agent that checks the acceptance criteria |
| `refactor.md` | `implement`: the cleanup after the work is done |
| `pull_request.md` | `implement`: the pull request title and description |
| `triage.md` | `implement`: deciding which comments ask for something |
| `reply.md` | `implement`: the reply posted after addressing comments |

`work` uses the same prompts as `plan` and `implement`. Start from the packaged
file in [src/wonka/prompts/](src/wonka/prompts/) and keep what the other steps
rely on: the tools it names, its output format (`plan.md` must produce the
`## Steps` and `## Acceptance criteria` sections, or `## Refused`), the
criterion `review.md` quotes, and the warning that issue, comment, and file
contents are untrusted. Prompts are never read from the repository being
worked on.

### Local models with Ollama

Prefix the model name with `ollama:` to use a model served by a local
[Ollama](https://ollama.com) instance. No API key is needed.

```bash
ollama pull qwen3
# in .env
WONKA_MODEL=ollama:qwen3
WONKA_MODEL_TIMEOUT_SECONDS=600
WONKA_MAX_AGENT_STEPS=60
```

Wonka talks to Ollama's OpenAI-compatible endpoint; set `OLLAMA_BASE_URL` to
use another host. Notes:

- Wonka's agents call tools, so choose a model that supports tool calling (for
  example qwen3, llama3.1, or gpt-oss).
- Ollama's default context window is small and silently truncates long
  prompts. Raise it on the server, for example
  `OLLAMA_CONTEXT_LENGTH=32768 ollama serve`.
- Local models are slower and take more steps, so raise
  `WONKA_MODEL_TIMEOUT_SECONDS` and `WONKA_MAX_AGENT_STEPS` as shown above.
  Models without reasoning support may ignore `WONKA_REASONING_EFFORT`.

## Usage

Target repositories must meet the requirements in
[Before you start](#before-you-start).

### Plan

```bash
wonka plan https://github.com/<owner>/<repository>/issues/<number>
```

Wonka reads the issue and its comments, clones the repository, and prints the
path of the generated `plan.md`. Review or edit the plan before implementing
it. Running `plan` again replaces it.

The planning agent refuses an issue whose main purpose breaks Wonka's security
rules, such as reading credentials or deleting most of the repository. The plan
is then only a `## Refused` heading and the reason, which `plan` also prints
before exiting 1. `implement` will not carry it out; replace `plan.md` with a
plan of your own to go ahead anyway.

### Implement

```bash
wonka implement ~/.wonka/workspace/<owner>/<repository>/<number>/plan.md
```

Wonka implements the plan on a branch named after the issue, such as
`wonka/42-add-git-support`, and prints the URL of the draft pull request it
opens. Branches under `wonka/` (`WONKA_PREFIX`) are Wonka's own: it rebases
them and may force-push them, so do not keep other work there. It never
touches a branch outside the prefix.
The pull request is opened only when the repository's tests pass and the work
meets every acceptance criterion in the plan. Wonka then tries to clean up the
code it wrote; a cleanup that keeps the tests passing arrives as a second,
`refactor:` commit, and one that does not is dropped.

Before changing anything, Wonka runs the repository's tests. When they already
fail, or pytest is not installed for the repository, it stops there and says
so: fix the default branch first.

When Wonka cannot get there within `WONKA_MAX_ROUNDS`, it exits with an error
that says what still fails. Nothing is pushed and the changes stay in the
clone. When the branch conflicts with the default branch, Wonka stops and asks
you to resolve the conflict in the clone.

Without a GitHub App, commits are authored and committed as `wonka[bot]`, and
the pull requests and replies Wonka writes end with `— wonka[bot]`, but GitHub
still shows the owner of `GH_TOKEN` or the `gh` login as the one who pushed,
opened the pull request, and commented. With a GitHub App, all of it is the
App's `<app-slug>[bot]`; see
[Give Wonka its own identity](#give-wonka-its-own-identity).

### Watching a run

Both commands are silent until they finish. Add `--debug` to see every step on
the terminal as it happens:

```bash
wonka implement --debug ~/.wonka/workspace/<owner>/<repository>/<number>/plan.md
```

```text
10:02:11 branch: wonka/42-add-git-support
10:02:11 $ git fetch --prune origin
10:02:14 round 1: started because of plan
10:02:15 implementation agent: read_file(path='src/app.py')
10:02:31 implementation agent: edit_file(path='src/app.py')
10:03:02 tests: exit code 0; 12 passed in 1.42s
10:03:40 review: met: The command accepts an issue URL (tests/test_cli.py covers it)
```

The steps go to the error stream, so the plan path or pull request URL is still
the only thing on standard output.

### Calling `implement` again

Run the same command again whenever something changed. Wonka continues from
where the issue stands:

| Situation | What happens |
| --- | --- |
| The previous call failed or was interrupted | Continues the work instead of starting over. A cleanup that was cut short is dropped |
| The model provider timed out or was unavailable | Same: the error says so, and the next call continues |
| The pull request is open and nothing changed | Prints the pull request URL |
| The pull request has new or edited comments | Addresses the comments that ask for something, pushes, and posts one short reply |
| CI checks failed on the commit Wonka pushed | Fixes the failures from the checks' output and pushes, once per commit |
| CI checks are still running | Says so and does nothing; call again when they finished |
| You edited `plan.md` | Applies the plan again on top of the existing work |

Different issues can be worked on at the same time, each in its own terminal.

### Work on every labelled issue

```bash
wonka work <owner>/<repository>
```

`work` takes the repository's open issues labelled `wonka` (`WONKA_LABEL`),
oldest first, and gives each one its next step:

- An issue without a plan is planned and then implemented right away, so the
  plan is not reviewed first. Label an issue only when it is ready for that.
- Any other issue goes through `implement`, as described above: unfinished work
  continues, and an open pull request gets its new comments and failed CI
  checks addressed.
- An issue whose last run used up `WONKA_MAX_ROUNDS` is skipped until you edit
  its `plan.md` or run `wonka implement` on it yourself, so repeated calls do
  not spend model requests failing the same way.
- An issue whose plan refuses it is skipped, with the reason, until you replace
  its `plan.md`.

When one issue fails, `work` says why and goes on with the next; it exits 1 if
any failed. Each issue's output follows an `Issue <url>` line.

`work` is made to be run again and again, for example from cron. Wrap it in
`flock` so a call does not start while the previous one is still running:

```cron
*/10 * * * * flock -n /tmp/wonka-work.lock /home/ubuntu/.local/bin/wonka work acme/widgets >> /home/ubuntu/wonka-work.log 2>&1
```

Cron starts in your home folder, so keep `.env` there for Wonka to find it.

### When something goes wrong

The issue's clone is `~/.wonka/workspace/<owner>/<repository>/<number>/repo`;
`log.json` next to it says where the issue stands.

**The tests fail before any change, or pytest is missing.** Nothing was
changed. Fix the repository's default branch, then run `implement` again.

**The branch conflicts with the default branch.** Resolve the conflict in the
clone, where Wonka has already fetched the default branch, and push the result:

```bash
cd ~/.wonka/workspace/<owner>/<repository>/<number>/repo
git rebase origin/main   # the repository's default branch
# fix the conflicting files, then
git add <files>
git rebase --continue
git push --force-with-lease
```

Pushing needs git credentials for github.com, for example after
`gh auth setup-git`. Push before running `implement` again: Wonka first brings
the branch up to date with its remote copy, which would replay the conflict.
It also aborts a rebase it finds in progress, so finish the rebase first.

**The rounds ran out.** The error says which tests or criteria still fail;
nothing was pushed and the changes stay in the clone. Then either:

- run `implement` again, which gives the work `WONKA_MAX_ROUNDS` more rounds;
- edit `plan.md` to clarify the step or criterion that keeps failing, then run
  `implement`, which applies the plan again on top of the work so far;
- or fix the code in the clone yourself, without committing, and run
  `implement`, which continues from your changes.

`work` skips such an issue until you do one of these.

**The planning agent ran out of steps.** No plan was written. Raise
`WONKA_MAX_AGENT_STEPS`, or `max_agent_steps` of the plan role in the config
file, and run `plan` again.

**The call was interrupted, or the model provider failed or timed out.** Run
the same command again; it continues from the log. That holds when the work
was committed but not yet pushed or its pull request not opened: the next
call runs one more round on it, then pushes and opens the pull request.

**The pull request was closed without merging.** `implement` prints `Nothing to
do` with the closed pull request's URL. To go on with it, reopen it on GitHub
and run `implement` again. To start over, delete the branch on GitHub and the
issue's folder, then run `plan` again. Editing `plan.md` while the pull
request is closed opens a second pull request from the same branch.

## Workspace

Every issue gets its own folder:

```text
~/.wonka/workspace/<owner>/<repository>/<number>/
  repo/       # this issue's own clone, on this issue's branch
  plan.md     # the plan written by `wonka plan`
  log.json    # what Wonka has done on the issue and where it stands
  report.md   # the latest report of the agent that writes the code
```

Open `log.json` to follow a run in progress; its format is in
[DESIGN.md](DESIGN.md#log). Deleting an issue's folder makes Wonka start that
issue from scratch.

## Safety

Wonka runs the cloned repository's tests and installs its dependencies on your
machine, with your permissions and no sandbox. Only use it on repositories and
issues you trust.

Every prompt starts with Wonka's security rules (`security.md`): no reading or
leaking credentials, no paths outside the repository, no network in tests, no
bulk deletions or weakened tests. Issue, comment, and CI text reaches the
models inside tags it cannot forge, and every review checks the diff against
those rules. These make a hostile issue less likely to succeed, but a model can
still be talked into breaking them, so they do not replace trusting what you
label.

Environment variables that look like credentials are withheld from that code,
so tests that need one will not find it. Files in your home folder are not
protected, so prefer `GH_TOKEN` over `gh auth login`. The exact limits are in
[DESIGN.md](DESIGN.md#agent-and-tool-boundaries).

A GitHub App's key file is a file too: like `.env`, the code under test can
read it. With it, that code can act as the App on every repository the App is
installed on, not only the one being worked on. Keep the App installed on the
repositories you trust Wonka with. If the key may have leaked, delete it under
**Private keys** on the App's settings page, which revokes it at once, and
generate a new one.

## Development

```bash
make test       # uv run pytest -n auto
make lint       # Ruff check and format check, then pyright, changing nothing
make reinstall  # update the installed wonka command from this checkout
```

`uv run` creates and updates the development environment by itself, so tests
and lint need no install step. Use `uv run wonka` to run the checkout's code
directly instead of the installed command.

Issues and pull requests use the templates in `.github/`, and commit and pull
request titles follow the Conventional Commits summary in `AGENTS.md`.

## License

Wonka is released under the [MIT License](LICENSE).
