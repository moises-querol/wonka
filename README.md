# Wonka

Wonka turns a GitHub issue into an implementation plan, implements that plan on
a branch of the issue's repository, and opens a draft pull request.

This file covers installing, configuring, and using Wonka. How it works inside
is described in [DESIGN.md](DESIGN.md).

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

Set `WONKA_MODEL` and the key of its provider. The provider follows from the
model's name:

| Model name | Provider | Key |
| --- | --- | --- |
| Starts with `claude` | Anthropic | `ANTHROPIC_API_KEY` |
| Starts with `mimo-` | Xiaomi MiMo | `MIMO_API_KEY` |
| Starts with `ollama:` | Local Ollama | None |
| Anything else | OpenAI | `OPENAI_API_KEY` |

Choose a model that is available to that provider account.

### GitHub

Wonka reads issues, clones, pushes, and opens pull requests through `gh`. Set
`GH_TOKEN` in `.env` to a GitHub token, or sign in once with `gh auth login`. A
fine-grained token needs read access to issues and read and write access to
contents and pull requests on the repositories you work on. To let Wonka fix
failed CI checks, it also needs read access to checks and Actions; without it
that step is skipped.

### Settings

| Setting | Default | Meaning |
| --- | --- | --- |
| `WONKA_MODEL` | `gpt-5.6-Terra` | Model that plans and writes code |
| `WONKA_REVIEW_MODEL` | Same as `WONKA_MODEL` | Model that reviews the work; its provider key is required too |
| `WONKA_REASONING_EFFORT` | `medium` | Reasoning effort passed to the model |
| `WONKA_MAX_AGENT_STEPS` | `20` | Step limit of one agent. A model decision is one step and running the tool calls it asked for is one more; the agent must finish before reaching the limit |
| `WONKA_MAX_ROUNDS` | `3` | Rounds of implementing, testing, and reviewing in one `implement` call |
| `WONKA_MODEL_TIMEOUT_SECONDS` | `120` | Time limit of one model request |
| `WONKA_COMMAND_TIMEOUT_SECONDS` | `300` | Time limit of one pytest, git, or `uv sync` command |
| `WONKA_PREFIX` | `wonka/` | Start of the names of Wonka's branches. Wonka only reuses branches under it |
| `WONKA_WORKSPACE` | `~/.wonka/workspace` | Folder that holds the issue folders |
| `OLLAMA_BASE_URL` | `http://localhost:11434/v1` | Address of the Ollama server |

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

Target repositories must be Python projects managed with uv and tested with
pytest: a committed `uv.lock` whose environment includes pytest. They must
also be ones your token can push to, such as those of your own organization.
Contributing through a fork is not supported. Wonka only reads comments written by the
repository's owners, members, and collaborators.

### Plan

```bash
wonka plan https://github.com/<owner>/<repository>/issues/<number>
```

Wonka reads the issue and its comments, clones the repository, and prints the
path of the generated `plan.md`. Review or edit the plan before implementing
it. Running `plan` again replaces it.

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

Commits are authored and committed as `wonka[bot]`, and the pull requests and
replies Wonka writes end with `— wonka[bot]`. GitHub itself still shows the
owner of `GH_TOKEN` as the one who pushed, opened the pull request, and
commented; to change that, give Wonka the token of a separate bot account.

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

## Deploying on EC2

[terraform/main.tf](terraform/main.tf) creates one `t3.small` Ubuntu instance in
`us-east-1`, with SSH open to any address (key login only). It needs
[Terraform](https://developer.hashicorp.com/terraform), AWS credentials in your
environment, and the key `~/.ssh/id_ed25519.pub`.

```bash
cd terraform
terraform init
terraform apply
```

To allow SSH only from your address, which is safer because the instance holds
your API key and `GH_TOKEN`, add `-var ssh_cidr=<your-public-ip>/32` to
`terraform apply` and `terraform destroy`.

Wonka is installed from your own session, so a private repository needs no
credentials on the instance. Connect with agent forwarding, so your local SSH
key reaches GitHub without being copied to the server:

```bash
ssh -A ubuntu@<public-ip>      # `apply` prints the address
git clone git@github.com:<owner>/wonka.git ~/Wonka
cd ~/Wonka && ./install.sh
```

Then edit `~/Wonka/.env` and set `WONKA_MODEL`, the provider key, and
`GH_TOKEN`; Terraform never handles secrets. Prefer `GH_TOKEN` to
`gh auth login`, as described under [Safety](#safety). To update Wonka later,
connect with `ssh -A` again and run `make update` in `~/Wonka`. Run
`terraform destroy` to remove everything, including the clones on the instance.

The region, size, and key are fixed in `main.tf`; edit them there. No IAM role
is attached and instance metadata requires IMDSv2, so code under test cannot
read instance credentials.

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

Environment variables that look like credentials are withheld from that code,
so tests that need one will not find it. Files in your home folder are not
protected, so prefer `GH_TOKEN` over `gh auth login`. The exact limits are in
[DESIGN.md](DESIGN.md#agent-and-tool-boundaries).

## Development

```bash
make test       # uv run pytest
make lint       # Ruff check and format check, changing nothing
make reinstall  # update the installed wonka command from this checkout
```

`uv run` creates and updates the development environment by itself, so tests
and lint need no install step. Use `uv run wonka` to run the checkout's code
directly instead of the installed command.

Issues and pull requests use the templates in `.github/`, and commit and pull
request titles follow the Conventional Commits summary in `AGENTS.md`.

GitHub Actions runs `make lint` and `make test` on every pull request and on
every push to `main`, on Python 3.11, the oldest version Wonka supports. A
second job runs `make tf-check` (`terraform fmt -check` and `terraform
validate` on `terraform/`); it needs no AWS credentials. Run `terraform fmt`
before committing changes there.
