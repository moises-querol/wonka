# Configuration

## Where settings live

| Place | Holds |
| --- | --- |
| `~/.wonka/config.toml`, or the file `WONKA_CONFIG` names | Every setting below; `config.example.toml` lists each with its default |
| `*.toml` in the `profiles` folder beside it | [Model profiles](#profiles) |
| `.env` or the environment | [Secrets, and a few switches](#environment-variables) |
| `.wonka.yaml` in a repository | [What that repository chooses for itself](#a-repositorys-own-settings) |

- Every setting is optional.
- Relative paths are relative to the config file.
- Numbers are whole and at least 1, unless the setting says that `0` is allowed.
- Any problem with the config file, such as an unknown setting, stops every
  command before anything is cloned.

## Environment variables

| Variable | Holds |
| --- | --- |
| `ANTHROPIC_API_KEY`, `OPENAI_API_KEY`, and the like | The key of each model provider you use, as [Built-in providers](#built-in-providers) lists |
| `GH_TOKEN` | The GitHub token for github.com; not needed after `gh auth login`, nor with a GitHub App |
| `GH_ENTERPRISE_TOKEN` | The GitHub token for the host `[github]` `url` names; not needed after `gh auth login --hostname <host>` |
| `WONKA_WEBHOOK_SECRET` | The secret of the webhook `wonka serve` receives |
| `WONKA_CONFIG` | The path of the config file, which must then exist |
| `WONKA_MODEL` | [A one-off model](#a-one-off-model) |
| `WONKA_DEV` | Dev mode, which `CONTRIBUTING.md` describes |

An empty value in `.env` counts as unset.

## Choose models

Three sections choose the models, each answering one question:

| Section | Answers |
| --- | --- |
| `profiles/*.toml` `[<name>]` | [Which model, and how it is tuned](#profiles) |
| `[roles]` | [Which profile each role runs](#roles) |
| `[max_agent_steps]` | [How many steps each role's agent may take](#step-limits) |

Inside the config file, a model is always a profile or `<provider>:<model>`,
never guessed, so a typo is an error.

### Example

`profiles/anthropic.toml`:

```toml
[opus-high]
provider = "anthropic"
model = "claude-opus-5-5"
reasoning_effort = "high"

[opus-low]
provider = "anthropic"
model = "claude-opus-5-5"
reasoning_effort = "low"
```

`profiles/openrouter.toml`:

```toml
[qwen-coder]
provider = "openrouter"
model = "qwen/qwen3-coder"
reasoning_effort = false                   # leave the field out of requests
timeout_seconds = 600
max_retries = 3
```

And `config.toml`:

```toml
[providers.gateway]
api = "openai-chat"                        # or openai-responses, anthropic, gemini
base_url = "https://llm.example.com/v1"    # required for openai-chat
api_key_env = "GATEWAY_API_KEY"            # must end in _KEY, _TOKEN, or _SECRET

[roles]
default = "opus-low"
plan = "opus-high"
review = "qwen-coder"
triage = "anthropic:claude-haiku-5-5"

[max_agent_steps]
implement = 60
refactor = 60
```

## Profiles

Each `*.toml` file in the `profiles` folder beside the config file holds
profiles, one table each, named after the profile. Split them however suits you,
such as one file per provider.

| Setting in `[<name>]` | Default | Meaning |
| --- | --- | --- |
| `provider` | Required | A [built-in provider](#built-in-providers), or one your config file describes |
| `model` | Required | The model's name, as the provider writes it |
| `reasoning_effort` | `medium` | [How hard the model reasons](#reasoning-effort); `false` leaves it out of requests |
| `efforts` | None | Other names for effort levels, for this profile only, such as `{ xhigh = "high", max = "high" }` |
| `timeout_seconds` | `120` | How long a model request may wait for the next piece of its answer |
| `max_retries` | `3` | Retries of a request that fails before its answer begins; `0` turns them off |
| `max_output_tokens` | The provider's | The most tokens one answer may take: 32,768 for `mimo`, 65,536 for `deepseek`, `qwen`, and `zai`, the client's own for the others |

- Two profiles may run the same model with different tuning.
- A name may not contain `:`, and one defined in two files is an error.
- **What is retried:** a 429, a 5xx, a lost connection, or a timeout, after
  waiting for `Retry-After` or 5 to 60 seconds. A 429 for a spent quota or
  credit is not retried.

### Reasoning effort

`reasoning_effort` takes `none`, `minimal`, `low`, `medium`, `high`, `xhigh`, or
`max` for every provider. Some have fewer levels, and get their nearest one,
rounding up:

| Provider | Levels |
| --- | --- |
| Moonshot, DeepSeek, Z.ai | Kimi K3, DeepSeek V4, and GLM-5.3 accept only `low`, `high`, and `max` |
| Gemini | Stops at `high`, so `xhigh` and `max` send that; `none` sends `minimal` |
| OpenRouter | Stops at `xhigh`, so `max` sends that |
| Anthropic, Qwen Cloud | `none` and `minimal` send `low`; Qwen Cloud itself maps `high` and `max` to `xhigh` on Qwen 3.8 |

## Roles

Each agent has a role, named after its prompt:

| Roles | Kind |
| --- | --- |
| `plan`, `implement`, `review`, `refactor`, `rebase` | Agents, each with a step limit |
| `triage`, `amend`, `pull_request`, `commit`, `reply`, `lessons` | A single call, with no step limit |

| Setting in `[roles]` | Default | Meaning |
| --- | --- | --- |
| `default` | `gpt-5.6-Terra` | Profile, or `<provider>:<model>`, of every role not listed |
| `<role>` | `default` | Profile, or `<provider>:<model>` with the built-in tuning, the role runs |

- A role cannot change its profile's tuning: to run a role at another effort,
  define another profile and point the role at it.
- `plan` checks the plan role's key at start, and `apply`, `work`, and `serve`
  check every role's key; `status` and `clean` check none.
- `wonka doctor` lists each role with its profile, model, effort, and step
  limit.

## Step limits

`[max_agent_steps]` sets how many steps one agent may take:

| Setting in `[max_agent_steps]` | Default |
| --- | --- |
| `plan`, `review`, `rebase` | `40` |
| `implement` | `120` |
| `refactor` | `60` |
| `default` | Unset; when set, it replaces the default of every role not listed |

The single-call roles take no limit, and setting one is an error.

A review that reaches its step or time limit is followed, in the same round, by
a second review of only the criteria still without a verdict, given what the
first one read so it need not search again. The round fails for an unfinished
review only when that one leaves some without a verdict too.

## Providers

### Built-in providers

| Provider | Serves | Key |
| --- | --- | --- |
| `anthropic` | Anthropic | `ANTHROPIC_API_KEY` |
| `openai` | OpenAI | `OPENAI_API_KEY` |
| `gemini` | Google Gemini | `GEMINI_API_KEY` |
| `mimo` | Xiaomi MiMo | `MIMO_API_KEY` |
| `moonshot` | Moonshot AI | `MOONSHOT_API_KEY` |
| `deepseek` | DeepSeek | `DEEPSEEK_API_KEY` |
| `qwen` | Qwen Cloud in Singapore | `QWEN_API_KEY` |
| `zai` | Z.ai, for GLM models; takes GLM Coding Plan keys too | `ZAI_API_KEY` |
| `openrouter` | Many makers' models with one key, under OpenRouter's names for them, such as `openrouter:anthropic/claude-sonnet-5.5` | `OPENROUTER_API_KEY` |
| `ollama` | [Local models](#local-models-with-ollama) | None |

### Provider settings

Describe any other server, such as vLLM or a company gateway, in a
`[providers.<name>]` table, as `[providers.gateway]` does in the
[example](#example):

| Setting in `[providers.<name>]` | Default | Meaning |
| --- | --- | --- |
| `api` | Required | The API the server speaks: `openai-chat`, `openai-responses`, `anthropic`, or `gemini` |
| `base_url` | The API's own address | The server's address; required for `openai-chat` |
| `api_key_env` | None | The variable that holds the key, whose name must end in `_KEY`, `_TOKEN`, or `_SECRET`. The key itself never goes in the file |

A table named after a built-in provider changes only the fields it sets.

### Regions and plans

Some keys work only at the address of the region or plan that issued them:

| Keys | `base_url` |
| --- | --- |
| Moonshot, issued in mainland China | `https://api.moonshot.cn/v1` |
| Z.ai, issued on open.bigmodel.cn | `https://open.bigmodel.cn/api/anthropic` |
| Qwen Cloud, issued in another region, such as `eu-central-1` | `https://eu-central-1.maas.qwencloudapi.com/apps/anthropic` |
| Qwen Cloud Token Plan | `https://token-plan.maas.qwencloudapi.com/apps/anthropic` |

```toml
[providers.qwen]
base_url = "https://eu-central-1.maas.qwencloudapi.com/apps/anthropic"
```

## A one-off model

### With `WONKA_MODEL`

`WONKA_MODEL` replaces `default` in `[roles]` for a one-off run, so it runs
every role the file does not list:

```bash
WONKA_MODEL=kimi-k3.1-pro wonka work acme/widgets
```

It takes a profile, `<provider>:<model>`, or a bare model name, which picks
its provider:

| Model name | Provider |
| --- | --- |
| `claude…` | Anthropic |
| `gemini-…` | Google Gemini |
| `mimo-…` | Xiaomi MiMo |
| `kimi-…` or `moonshot-…` | Moonshot AI |
| `deepseek-…` | DeepSeek |
| `qwen…` | Qwen Cloud |
| `glm-…` | Z.ai |
| `openrouter:…` | OpenRouter |
| `ollama:…` | Local Ollama |
| Anything else | OpenAI |

### With `--profile`

`--profile <name>` on `plan`, `apply`, or `work` runs every role of that call
with one profile of `profiles/*.toml`, whatever `[roles]`, a repository's
`.wonka.yaml`, and `WONKA_MODEL` say, such as to compare models on the same
issues:

```bash
wonka plan --profile glm-high acme/widgets#42
wonka apply --profile glm-high acme/widgets#42
```

- It takes only a profile's name, not `<provider>:<model>` or a bare model
  name; any other name stops the command before anything is cloned.
- Each role keeps its `[max_agent_steps]` limit.
- The command needs only that profile's provider key.

## Local models with Ollama

In `profiles/ollama.toml`:

```toml
[qwen]
provider = "ollama"
model = "qwen3"
timeout_seconds = 600
```

In `config.toml`:

```toml
[roles]
default = "qwen"

[max_agent_steps]
default = 60
```

- Wonka uses Ollama's OpenAI-compatible endpoint at
  `http://localhost:11434/v1`; `base_url` in `[providers.ollama]` changes it.
- Choose a model with tool calling, such as qwen3, llama3.1, or gpt-oss.
- Raise Ollama's small default context, for example
  `OLLAMA_CONTEXT_LENGTH=32768 ollama serve`.

## GitHub

Every setting here goes in the `[github]` table.

### Issues and repositories

| Setting | Default | Meaning |
| --- | --- | --- |
| `url` | `https://github.com` | Web address of the GitHub host issues and repositories live on; see [GitHub Enterprise](github-access.md#github-enterprise) |
| `repositories` | Unset | `<owner>/<repository>` list `wonka work` takes when given none; wins over `org` |
| `org` | Unset | Organisation or user whose repositories `wonka work` takes when given none |
| `code_repositories` | Unset | `<owner>/<repository>` list that issues may change [instead of their own repository](run-for-your-team.md#code-in-other-repositories) |
| `label` | `wonka` | Label of the issues `wonka work` takes |
| `status_label_prefix` | `wk-` | Prefix of Wonka's [status labels](run-for-your-team.md#status-labels); `""` for none. It may not start with the `label` and a colon |
| `max_open_pull_requests` | `5` | Open pull requests in a repository at which `wonka work` [starts no other issue](run-for-your-team.md#limit-open-pull-requests) |

### Branch settings

| Setting | Default | Meaning |
| --- | --- | --- |
| `branch_prefix` | `wonka/` | Prefix of the [branches Wonka owns](pull-requests.md#the-branches-wonka-owns), and may force-push |
| `base_branch` | Unset | Branch Wonka's work starts from and its pull requests target, such as `develop`; unset, the repository's default branch |
| `branch_update` | `rebase` | How a branch behind the base branch [catches up](follow-ups.md#keeping-up-with-the-base-branch): `rebase` or `merge` |

### Pull request settings

| Setting | Default | Meaning |
| --- | --- | --- |
| `draft` | `until-green` | When a pull request is a [draft](pull-requests.md#drafts): `until-green`, until its checks pass; `always`; or `never` |
| `squash` | `true` | [Squash](pull-requests.md#squashing) the branch into one commit when Wonka first marks it ready; `false` keeps every commit |
| `auto_merge` | `never` | Largest measured size of green, fully Wonka-authored pull request Wonka [merges](pull-requests.md#merging-small-pull-requests), or adds to the merge queue where the base branch requires one: `never`, `S`, `M`, or `yolo` for any size |
| `skip_checks` | `[".github/dependabot.yml"]` | CI checks and commit statuses to ignore, `*` as wildcard, such as `["deploy-*"]`; setting it replaces the default |

### Comment settings

| Setting | Default | Meaning |
| --- | --- | --- |
| `trusted_associations` | `["OWNER", "MEMBER", "COLLABORATOR"]` | Repository roles whose [comments Wonka reads](follow-ups.md#whose-comments-count) and whose commands it takes; any non-empty list of these three |
| `trusted_logins` | `[]` | Logins whose comments Wonka reads whatever their role, such as `["coderabbitai[bot]"]` |
| `max_bot_runs` | `3` | Runs in a row started only by bots' comments, after which bots are ignored on that pull request |
| `resolve_threads` | `bots` | [Threads Wonka resolves](follow-ups.md#review-threads) after changing code for them: `bots`, those a bot started; `always`; or `never` |

### Identity settings

| Setting | Default | Meaning |
| --- | --- | --- |
| `app_id` | Unset | ID of the [GitHub App](github-access.md#give-wonka-its-own-identity) to act as, instead of the owner of the `gh` token; needs `app_key_file` |
| `app_key_file` | Unset | Path of that App's private key, a `.pem` file; needs `app_id` |
| `commit_email_domain` | Unset | Commit as `wonka-bot@<domain>` instead of `wonka-bot@noreply.invalid`; an error with an App, whose commits use its own address |

## Apply

Every setting here goes in the `[apply]` table and limits one run:

| Setting | Default | Meaning |
| --- | --- | --- |
| `max_rounds` | `5` | Rounds per call, and conflict attempts per commit |
| `command_timeout_seconds` | `300` | Time limit of one test, git, install, or agent command |
| `agent_timeout_seconds` | `3600` | Time limit of one agent: a planning, or one round's implementation, review, refactor, or conflict resolution. Unlike a profile's `timeout_seconds`, it also stops a model that keeps answering |
| `max_opened_issues` | `3` | Bug or question [issues one run may open for later](follow-ups.md#issues-for-later) |
| `work_filed_bugs` | `false` | Give the bugs a run files the `wonka` label, unless the run works on a filed issue |

## Budget

| Setting in `[budget]` | Default | Meaning |
| --- | --- | --- |
| `max_tokens_per_repository_per_day` | Unset | Tokens issues changing one repository may spend in a UTC day; at the limit no new step starts, and running steps stop at their next round boundary. Unset, no limit |

It counts every kind of token, as [Token usage](track-the-work.md#token-usage) explains.

## Serve

| Setting in `[serve]` | Default | Meaning |
| --- | --- | --- |
| `address` | `127.0.0.1:8080` | Host and port `wonka serve` listens on |
| `workers` | `2` | Issues `wonka serve` acts on at once; `1` takes them one at a time. `wonka status --history` reports it |
| `shutdown_seconds` | `60` | Seconds running actions get to finish once `wonka serve` is asked to stop |

## Retention

| Setting in `[retention]` | Default | Meaning |
| --- | --- | --- |
| `clone_days` | `0` | Days a finished issue's folder of clones is kept; `0` deletes it as the step that finishes the issue ends |
| `record_days` | `30` | Days a finished issue's log and plan, archived lessons, and database copies are kept; `0` deletes the log and plan with the clone |
| `lessons` | `true` | `false` learns and compiles no lessons, gives agents none, and has `clean` forget every lesson kept |

[Data Wonka keeps](data.md) lists what each one covers.

## Dependencies

`[dependencies]` sets which new packages Wonka
[installs](approving-packages.md), and how strictly it checks them.

| Setting in `[dependencies]` | Default | Meaning |
| --- | --- | --- |
| `new_packages` | `auto` | [What Wonka does](#choose-who-approves-packages) when an issue needs a package, or a version of one, that the base branch does not have |
| `min_age_days` | `7` | A version released less than this many days ago fails; with `0` none fails for its age |
| `refuse_severity` | `high` | A package with a known vulnerability of this severity or above fails: `low`, `moderate`, `high`, or `critical`. One of unknown severity fails too, and a lower one is only listed |

- Only this config file sets them, never a repository's own settings.
- Unless `new_packages` is `never`, this host must reach `https://api.osv.dev`,
  where the known reports come from, and the registries that say when each
  version was released:
  - Python: `https://pypi.org`;
  - Node: `https://registry.npmjs.org`;
  - Go: `https://proxy.golang.org`, `https://sum.golang.org`, and
    `https://index.golang.org`;
  - Rust: `https://index.crates.io` and `https://static.crates.io`.

### Choose who approves packages

| `new_packages` | What Wonka does |
| --- | --- |
| `auto` (default) | Installs the packages when all of them pass every check, and otherwise waits for a person |
| `ask` | Always waits for a person |
| `never` | Adds none |

Packages already on the base branch install with any value.

`auto` does not catch a wrong or look-alike package that is old enough and has
no reports, and it installs one known to run its own code while installing. With
`auto_merge` on, nobody may look at either before the merge. Set `ask` to have a
person look at each list first.

### Malware

No setting lets a package through whose report marks it as malware: a person
would have to accept that report by its ID. Some malware is reported without
that mark and counts as an ordinary vulnerability, so below `refuse_severity` it
is only listed.

## Sandbox

| Setting in `[sandbox]` | Default | Meaning |
| --- | --- | --- |
| `runtime` | Unset: Podman's default | OCI runtime every container runs under, a name Podman knows or a path, such as `runsc` for gVisor, which puts a user-space kernel between the repository's code and the host's |
| `install_proxy` | Unset: the install reaches the internet | The operator's proxy, an `http://` or `https://` URL with a port, as in `http://proxy.example.com:3128`. Set, the install's downloads carry `HTTP_PROXY`, `HTTPS_PROXY`, `ALL_PROXY`, and an empty `NO_PROXY`, and its container reaches only that proxy, so private, link-local, and metadata addresses of IPv4 and IPv6 stay out of reach. An install stops with an error, instead of running with the wider network, when pasta cannot keep it to the proxy |

`wonka doctor` checks that Podman finds the runtime and probes the image under it, and,
when `install_proxy` is set, that pasta can keep an install to the proxy.

## Toolchain images

These apply to every repository of a toolchain: `python`, `go`, `node`, or
`rust`.

| Setting | Default | Meaning |
| --- | --- | --- |
| `[toolchains.<name>]` `image` | The shipped image, as [Sandbox images](safety.md#sandbox-images) lists | Podman image the toolchain's install, tests, and guideline commands run in |
| `[toolchains.<name>]` `default_version` | `1` for `go` and `rust`, `lts` for `node`, unset for `python` | What `{version}` becomes in a folder that declares no version |
| `[toolchains]` `allowed_images` | `[]` | Patterns, `*` as wildcard, such as `["ghcr.io/acme/*"]`, one of which an image a repository's `.wonka.yaml` names must match; empty, the file may name none |

- **The version.** `{version}` in `image` becomes the version the folder
  declares, else `default_version`. An image with `{version}` and no version to
  put there stops the run naming the table.
- **The registry.** Name it, as in `docker.io/library/golang:{version}`: Wonka
  pulls only such a name, and a short one resolves only where Podman has an
  alias for it.
- **One repository's image.** A repository's own `image` still wins.
- **Linting Rust.** Set `rust`'s to an image with clippy and rustfmt.

## Repository overrides

A `[repositories."<owner>/<repository>"]` table overrides the
[toolchain](toolchains.md) Wonka detects in one repository:

| Setting | Default | Meaning |
| --- | --- | --- |
| `image` | The toolchain's | Podman image the root's code runs in. `{version}` works as in [Toolchain images](#toolchain-images), except for a root no toolchain's files name |
| `install` | Detected | Command that installs the root's dependencies |
| `test` | Detected | Command that runs the root's tests |
| `lint` | Detected | List of commands that lint the root; `[]` removes them |
| `folders` | Every top-level folder | Folders, relative to the root, that may hold a toolchain besides the root's, such as `["apps/web"]`; they replace the top-level ones |

Any other field stops every command.

## Paths

| Setting in `[paths]` | Default | Meaning |
| --- | --- | --- |
| `workspace` | `~/.wonka/workspace` | Folder of the issue folders, and of the database unless `database` is set, as [Workspace](workspace.md) describes |
| `database` | `<workspace>/wonka.db` | The database file, which keeps every issue's log, history, and usage |
| `prompts` | `~/.wonka/prompts` | Folder of [prompt overrides](#prompts) |

## A repository's own settings

A repository Wonka works on may commit `.wonka.yaml`, or `.wonka.yml`, at its
root to say how Wonka treats it. Its maintainers then review the settings in
pull requests like any other change, and need no access to your config:

```yaml
# yaml-language-server: $schema=https://moises-querol.github.io/wonka/schema/wonka.v1.json
version: 1
pull_requests:
  draft: always
  squash: false
  branch_update: merge
  base_branch: develop
merging:
  auto_merge: S
  skip_checks: ["Vercel*"]
roles:
  implement: opus-high
toolchains:
  go:
    image: ghcr.io/acme/go-build:{version}
```

### How the file is read

- **Where it is read.** Each plan and apply step reads the file from the head
  of the repository's default branch, as the step fetched it, never from an
  issue branch, a pull request, or the clone's files. A change to it takes
  effect once it reaches the default branch, so a pull request cannot change
  the settings that merge it. With both names present, `.wonka.yaml` wins and
  the issue's `log.json` notes that `.wonka.yml` was ignored.
- **Precedence.** Wonka's defaults, then `[github]`, then
  `[repositories."<owner>/<repository>"]`, then the file, then your limits.
  `wonka work --yolo` still merges any size.
- **Mistakes.** A file that fails validation, is larger than 64 KiB, uses a
  YAML anchor (`&name`) or alias (`*name`), or is a symbolic link is not
  applied at all: the step runs with your settings alone.
  Wonka comments the errors, each naming the file, the key path, and the
  reason, once on the issue or pull request it is working on, and again only
  after the file changes on the default branch.
- **What applied.** The `settings` entry of the issue's `log.json` holds each
  setting the last step used and its source: `default`, `config`, or
  `repository`, with the image each toolchain ran in and its source.
  `wonka doctor <owner>/<repository>` prints the same for a repository, or
  the file's errors.
- **Schema.** Editors that read the comment above check the file against the
  schema at that address.

### Keys a repository can set

| Key | Owner | Limit |
| --- | --- | --- |
| `version` | Required | `1` |
| `pull_requests.draft` | Repository | `until-green`, `always`, or `never`; replaces `[github]` `draft` |
| `pull_requests.squash` | Repository | `true` or `false`; replaces `[github]` `squash` |
| `pull_requests.branch_update` | Repository | `rebase` or `merge`; replaces `[github]` `branch_update` |
| `pull_requests.base_branch` | Repository | A branch the repository has; replaces `[github]` `base_branch`. The file itself is still read from the default branch |
| `pull_requests.resolve_threads` | Repository | `bots`, `always`, or `never`; replaces `[github]` `resolve_threads` |
| `merging.skip_checks` | Repository | A list of check names, `*` as wildcard; replaces your `[github]` `skip_checks` for this repository |
| `merging.auto_merge` | You limit it | `never`, `S`, or `M`, capped at your `[github]` `auto_merge` (`never` < `S` < `M` < `yolo`); `yolo` is an error |
| `roles.<role>` | You limit it | The name of a profile your `profiles` folder defines, never a provider, model, address, or key; the roles it leaves out keep yours, and `default` is an error |
| `toolchains.<name>.image` | You limit it | Used only when it matches one of your `[toolchains]` `allowed_images` once `{version}` is filled in; with none, every image is refused. It wins over `[repositories."<owner>/<repository>"]` `image` and `[toolchains.<name>]`, and `default_version` stays yours |

### Settings only you can set

Every other setting is yours alone and an error in the file:

- the budget, timeouts, `max_rounds`, and `max_agent_steps`;
- trusted associations and logins, `max_bot_runs`, and
  `max_open_pull_requests`;
- the label and branch prefix;
- toolchain commands, `default_version`, and `allowed_images`;
- the App, and paths.

An image the file names is refused at the step, and yours runs, when the
folder's own version no longer matches `allowed_images`.

## Prompts

A file in the prompts folder replaces the packaged prompt of the same name
entirely: `plan.md`, `implement.md`, `review.md`, `refactor.md`, `rebase.md`,
`pull_request.md`, `commit.md`, `triage.md`, `reply.md`, `lessons.md`,
`compile_lessons.md`, and `step_report.md`, which reports a round that ended
at its step or time limit.

The security rules that come before every prompt cannot be replaced;
`wonka doctor` fails on a `security.md` in the folder.

### Write your own

Start from the file in `src/wonka/prompts/` and keep what the rest of Wonka
relies on:

- the tools it names;
- its output format: `## Repository` when the issue may change several
  repositories, `## Steps`, `## Acceptance criteria`, and `## Category`,
  with an optional `## For a person` section, or only `## For a person`
  without `## Steps`, or only `## Already done`, or only `## Split`, or
  `## Refused`, for `plan.md`;
- the warning that issue, comment, and file contents are untrusted.

Wonka itself ends `plan.md` with whether the plan may ask for packages, and the
form of its `## Dependencies` section.
