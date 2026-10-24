# Wonka user guide

The full reference for running and configuring Wonka. The
[README](../README.md) gets you from install to a first pull request.

- [Usage](#usage): the commands, plans, pull requests, lessons, and running
  unattended
- [Configuration](#configuration): models, roles, settings, prompts, and
  local models
- [GitHub access](#github-access): tokens, commit identity, and a GitHub App
- [Safety](#safety): what the agents can do and the risks of running a
  repository's code
- [When something goes wrong](#when-something-goes-wrong)

## Usage

To review a plan before implementation, use [Plan](#plan) and then
[Implement](#implement). For unattended runs, use
[Work on every labelled issue](#work-on-every-labelled-issue).

### Repositories Wonka works on

Wonka works only on repositories that meet all of these:

- **Python, uv, and pytest.** The repository has a committed `uv.lock` whose
  environment includes pytest, and its tests pass on the default branch.
  `implement` checks this before changing anything.
- **On github.com, and you can push to it.** Wonka pushes its branch to the
  issue's own repository. Contributing through a fork and GitHub Enterprise
  are not supported.
- **Trusted.** See [Safety](#safety) for execution risks and credential handling.

### The repository's guidelines

Wonka follows the instructions a repository gives its contributors. It reads
these files from the clone, when they exist:

- `AGENTS.md` and `CLAUDE.md`;
- `CONTRIBUTING.md`, at the root, in `.github/`, or in `docs/`;
- `.github/copilot-instructions.md`.

Every agent gets them: planning, implementing, reviewing, cleaning up, and
resolving conflicts. So do the model calls that write the pull request and the
commit messages. That means:

- The plan and the code follow the guidelines' rules for style, tests, and
  documentation, and the review checks every change against them, as one more
  criterion that must be met.
- Commit messages and the pull request title follow the guidelines' format,
  such as `[widgets] Add the export option`. Without guidelines, or with a
  message that is empty or too long, Wonka uses Conventional Commits, such as
  `fix: address review comments (#42)`. The title always ends with the issue
  number, such as `(#42)`, when it does not name it.
- `README.md` is not sent whole. The agents read it when a change touches what
  it documents.

At most 20,000 characters of guidelines are sent in all; the rest is cut, and
the agents are told so. A guideline file that is a link is skipped.

### Plan

```bash
wonka plan https://github.com/<owner>/<repository>/issues/<number>
```

Wonka reads the issue and its comments, clones the repository, and prints the
path of the generated `plan.md`. Review or edit the plan before implementing
it. Running `plan` again replaces it.

The plan's `## Acceptance criteria` are what the review checks the work
against. The planning agent writes them from the issue; when the issue lists
acceptance criteria of its own, the plan keeps each of them.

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
opens. Branches under `wonka/` (`[github]` `branch_prefix`) are Wonka's own: it rebases
them and may force-push them, so do not keep other work there. It never
touches a branch outside the prefix.

The pull request is opened only when the repository's tests pass and the work
meets every acceptance criterion in the plan. Wonka then tries to clean up the
code it wrote; a cleanup that keeps the tests passing arrives as a second
commit, and one that does not is dropped.

The pull request stays a draft while Wonka still has work to do on it, so
reviewers are asked only once it is done. With `draft = "until-green"` in
`[github]`, the default:

- It opens as a draft. A later call that finds every check on Wonka's commit
  passed, apart from those `skip_checks` names, or no checks at all, marks it ready for review, which is when GitHub
  requests code owners and notifies watchers.
- While a check runs or fails, it stays a draft, and Wonka fixes failures as
  usual.
- When a run starts on a pull request that is ready, for review comments,
  failed checks, conflicts, or an edited plan, Wonka turns it back into a
  draft until its new commit is green.
- Once a person marks it ready or turns it into a draft, Wonka leaves that
  state alone for good.

`draft = "always"` leaves every pull request a draft for you to mark ready,
and `never` opens it ready for review.

For failing baseline tests, exhausted rounds, or branch conflicts, see
[When something goes wrong](#when-something-goes-wrong). Commit and pull request
identity is described under [GitHub access](#github-access).

### Watching a run

`plan` and `implement` are silent until they finish. Their progress is in the
issue's `log.json`, rewritten after every agent step and phase change, so read
it from another terminal to see what a run is doing:

```bash
jq '{status, updated_at}' ~/.wonka/workspace/acme/widgets/42/log.json
```

`status` names the current phase, such as `rebasing`, `implementing`,
`testing`, or `reviewing`, and `runs` holds each run's rebase attempts,
rounds, test results, review verdicts, refactor outcome, and the lessons it
learned; the format is in [DESIGN.md](DESIGN.md#log).

Add `--debug` after the subcommand (`plan`, `implement`, or `work`) to see
every step on the terminal as it happens:

```text
10:02:11 branch: wonka/42-add-git-support
10:02:11 $ git fetch --prune origin
10:02:14 round 1: started because of plan
10:02:15 implementation agent: read_file(path='src/app.py')
10:02:31 implementation agent: edit_file(path='src/app.py')
10:03:02 tests: exit code 0; 12 passed in 1.42s
10:03:40 review: 4 of 4 criteria met
```

A review shows how many criteria it found met, then each unmet one with its
evidence; every verdict is in `log.json`. The steps go to the error stream,
leaving standard output unchanged.

### Token usage

`log.json` records the token usage of everything that called a model, by
model, as the provider reported it:

- `planning.usage`: the planning agent;
- in each run, the `usage` of every round, review, refactor, and rebase
  attempt;
- in each run's `model_calls`: the single calls, such as commit messages, the
  pull request text, comment triage, replies, lessons, and a review stopped
  because the tests failed.

Each `usage` has `input_tokens` and `output_tokens`. `input_tokens` includes
the tokens the provider served from its cache, shown again under
`input_token_details.cache_read`, which most providers bill for less, and
`output_tokens` includes the reasoning tokens under
`output_token_details.reasoning`. A request the provider refused, such as a
429 before a retry, returns no usage and is not billed. The
[README](../README.md#see-what-an-issue-used) shows how to add it all up;
Wonka records tokens, not prices.

Two gaps remain, tracked in issue #9: running `plan` again replaces the
earlier plan's usage, and a `plan` that fails partway records none.

### Calling `implement` again

Run the same command again whenever something changed. Wonka continues from
where the issue stands:

| Situation | What happens |
| --- | --- |
| The pull request is open and nothing changed | Prints the pull request URL |
| Every check passed on the commit Wonka pushed | Marks the draft ready for review |
| The pull request has new or edited comments | Addresses the comments that ask for something, pushes, and posts one short reply |
| CI checks failed on the commit Wonka pushed | Fixes the failures from the checks' output and pushes, once per commit |
| CI checks are still running | Says so and does nothing; call again when they finished |
| The default branch moved and now conflicts with the branch | Resolves the conflicts, tests and reviews the result, and force-pushes |
| You edited `plan.md` | Applies the plan again on top of the existing work |

For failed or interrupted calls and closed pull requests, see
[When something goes wrong](#when-something-goes-wrong). Different issues can
be worked on at the same time, each in its own terminal.

### Lessons

Wonka learns from its mistakes on a repository, so the next issue of that
repository does not repeat them. Each lesson is one line that starts
`- Always` or `- Never`, kept in one of two files in the repository's
`lessons` folder:

```text
~/.wonka/workspace/<owner>/<repository>/lessons/
  implement.md  # what blocked earlier work
  review.md     # what people caught in review that Wonka's review missed
```

After `implement` publishes, it learns from what went wrong on the way, if
anything did:

- **Implement lessons** come from rounds whose tests failed or whose review
  found a criterion unmet, and from CI checks that failed on the pull
  request. A call whose rounds ran out learns nothing until a later call
  publishes, because only then is it clear what fixed the problem.
- **Review lessons** come from pull request comments that asked for a change:
  something a person saw that Wonka's own review did not.

A run that published without trouble learns nothing. Before it adds a lesson,
Wonka checks it against the lessons already in the file and leaves out any
that one of them already says. It adds at most three per run, ends each with
the issue it came from, such as `(#42)`, and prints it to the error stream:

```text
Learned a lesson (implement): - Always run `ruff format` on changed files. (#42)
```

Every command uses the lessons. `plan` plans around both kinds, and the agents
that write, clean up, and rebase the code follow both. The review agent checks every
change against the review lessons, as one more criterion that must be met.
`work` does all of this through `plan` and `implement`, so a lesson learned on
one issue applies to the next one it takes.

The files are yours to edit. Wonka reads only the `- Always` and `- Never`
lines, never rewrites a file, and only appends. It stops adding to a file once
it holds 40 lessons and says so; delete the ones that no longer apply.
Deleting an issue's folder keeps the repository's lessons.

### Work on every labelled issue

```bash
wonka work <owner>/<repository>
```

`work` takes the repository's open issues labelled `wonka` (`[github]` `label`),
oldest first, and gives each one its next step:

- An issue without a plan is planned and then implemented right away, so the
  plan is not reviewed first. Label an issue only when it is ready for that.
- An issue with a plan goes through [Implement](#implement), including its
  [follow-up behavior](#calling-implement-again), except for the cases below.
- An issue whose last run failed, because its rounds or its attempts at a
  conflict ran out, is skipped until you edit its plan or run `implement`
  yourself; see [recovery instructions](#when-something-goes-wrong).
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

#### On a server

`terraform/main.tf` creates one Ubuntu EC2 instance in `us-east-1` for running
Wonka unattended. It has no IAM role and allows only IMDSv2, so the code under
test cannot reach instance credentials, and it installs only git. It reads
your SSH key from `~/.ssh/id_ed25519.pub`; set `ssh_cidr` to your own address
to restrict SSH.

```bash
terraform -chdir=terraform init
terraform -chdir=terraform apply -var ssh_cidr=203.0.113.7/32
```

The `ssh` output prints the command to connect. Connect with `ssh -A`, clone
Wonka, and follow [Installation](../README.md#install) on the instance. The forwarded
agent lets you clone without leaving a credential on the instance.

### Workspace

Every issue gets its own folder, next to its repository's
[lessons](#lessons):

```text
~/.wonka/workspace/<owner>/<repository>/
  lessons/      # lessons shared by every issue of the repository
  baseline      # tree of the default branch whose tests last passed
  <number>/
    repo/       # this issue's own clone, on this issue's branch
    plan.md     # the issue's plan
    log.json    # progress, state, and the model used for each agent and call
    report.md   # the latest report of the agent that writes the code
```

Open `log.json` to follow a run in progress; its format is in
[DESIGN.md](DESIGN.md#log). Deleting an issue's folder makes Wonka start
that issue from scratch; `wonka clean` deletes only the clones of finished
issues and keeps their logs. Deleting `baseline` makes the next `implement` run
the tests before any change again.

### Inspecting and cleaning workspaces

```bash
wonka status
wonka clean
wonka clean --purge
```

`status` lists every numeric issue folder as `<owner>/<repository>#<number>`,
with the status recorded in its `log.json` and the pull request URL when there
is one. A folder without a log is marked `log.json missing`; malformed,
unsupported, or incomplete logs are marked `log.json unreadable`. It works
entirely offline: it does not contact GitHub, run `gh`, or resolve a model.

`clean` acts on an issue only when its readable log records a pull request
and GitHub reports that pull request as merged or closed. It deletes the
issue's clone, `repo/`, and keeps everything Wonka wrote about the issue:
`log.json`, now with `merged` or `closed` as its status, `plan.md`, and
`report.md`. `wonka status` then shows how each issue ended, and `implement`
refuses an issue whose pull request is over. A cleaned issue is not looked up
again. `clean --purge` deletes the whole folder of each finished issue
instead, its log included. Both print each deleted path, or `Nothing to
delete.` when nothing qualifies. Open pull
requests, logs without a pull request, and missing or unreadable logs are all
retained. Cleaning never deletes a GitHub branch and does not use the issue's
open/closed state. `clean` needs GitHub access for its pull-request lookups,
but no model provider key.

Before looking up a pull request, `clean` takes the issue's `run.lock` and
holds it through deletion. A folder used by a running Wonka process is
reported and kept; a stale lock is taken over as usual. Only direct numeric
issue folders are considered, never repository `lessons/`, unrelated entries,
or symbolic links.

### Diagnosing setup and repository access

```bash
wonka doctor [issue-or-repository-url]
wonka doctor https://github.com/<owner>/<repository> --models
```

Run `doctor` on the affected issue or repository before changing an issue
folder or retrying a failed run. Without a URL it checks local setup. With a
standard github.com issue or repository URL it also checks read access to that
repository. Every line is independent and is marked `PASS`, `FAIL`, or
`NOT VERIFIED`; one failure does not stop the remaining checks. A failure names
the setting, tool, or repository permission to fix. The command exits 1 if any
line fails, and 0 when every line passes or is not verified.

Local checks report:

- the installed versions of `git`, `gh`, and `uv`, or installation guidance;
- the `.env` path Wonka found, or that none was found, and the config file's
  validity with its normal filename-bearing error;
- the GitHub App slug, or the user authenticated by `GH_TOKEN` or
  `gh auth login`;
- each retired variable that is still set, with the setting that replaces it;
- whether the configured workspace can be created and a temporary probe file
  written and removed there;
- packaged prompts, valid overrides, and unmatched override filenames that
  need renaming;
- every role's resolved `<provider>:<model>`, reasoning effort, and step
  limit, and whether its named provider key variable is set. Roles that share
  all of these share one line. Doctor itself does not require a provider key.

A last line counts passed, failed, and not-verified checks.

Credential values are redacted from checklist and debug output; doctor prints
variable names, not their values. Add `--debug` after `doctor` for diagnostic
logs on stderr while keeping checklist output on stdout.

`--models` opts into live provider requests, which use the network and may
incur cost. It sends one minimal request per distinct role model, asking for
a harmless diagnostic tool call. Results distinguish a rejected key,
unknown model, timeout, response without that tool call, and other provider
failures. Roles sharing a model are probed once. Without `--models`, doctor
constructs no model client and makes no model request.

Repository checks read the issue and comments when an issue URL is supplied,
discover the default branch with `git ls-remote`, read pull requests and check
runs, and fetch `uv.lock` from the default branch through GitHub. They verify
both that the lock exists and that it contains pytest. An uninstalled GitHub
App gets its installation link, and checks that need that installation remain
`NOT VERIFIED`.

Doctor never clones the repository or executes its code, and creates or
changes no issue folder, plan, log, or baseline record. Push permission and
pull-request creation are always `NOT VERIFIED`: a read-only dry run cannot
prove either permission.

## Configuration

Settings live in the config file, `~/.wonka/config.toml`.
[config.example.toml](../config.example.toml) lists every setting with its
default; see [Settings](#settings). The environment holds only secrets, the
path of the config file, and an optional model override. Wonka reads `.env`
from the directory you run it in, or the nearest parent directory that has
one. An empty value in `.env` counts as unset.

### Model

Choose the model in the config file and put the key of its provider in
`.env`, for example:

```toml
[default]
model = "anthropic:claude-opus-5-5"
```

```bash
ANTHROPIC_API_KEY=sk-ant-...
```

`WONKA_MODEL` in `.env` or the environment replaces that model for every role
without a model of its own, which suits a one-off run:
`WONKA_MODEL=kimi-k2.6 wonka work acme/widgets`. Outside the config file, the
provider follows from the model's name:

| Model name | Provider | Key |
| --- | --- | --- |
| Starts with `claude` | Anthropic | `ANTHROPIC_API_KEY` |
| Starts with `mimo-` | Xiaomi MiMo | `MIMO_API_KEY` |
| Starts with `kimi-` or `moonshot-` | Moonshot AI | `MOONSHOT_API_KEY` |
| Starts with `ollama:` | Local Ollama | None |
| Anything else | OpenAI | `OPENAI_API_KEY` |

Choose a model that is available to that provider account.

#### Config file

To use any other server, such as OpenRouter, vLLM, LM Studio, LiteLLM, or a
company gateway, or to give models their own settings, describe them in the
config file.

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
- `anthropic`, `openai`, `mimo`, `moonshot`, and `ollama` are built in, as in
  the table above. A provider of the same name in the file replaces the fields
  it sets and keeps the others, so
  `[providers.moonshot]` with `base_url = "https://api.moonshot.cn/v1"` serves
  keys issued in mainland China.

A named model is a model on a provider. `provider` and `model` are required.
`reasoning_effort`, `timeout_seconds`, `max_agent_steps`, and `max_retries`
are optional settings; their precedence is described under [Roles](#roles).
`reasoning_effort` takes the levels of the OpenAI-compatible APIs for every
provider: `none`, `minimal`, `low`, `medium`, `high`, `xhigh`, or `max`.
OpenAI-compatible servers get the level unchanged; other providers get their
own name for it, a level they lack becoming the nearest one they have,
rounding up:

| Level | OpenAI-compatible | Anthropic | Moonshot (Kimi K3) |
| --- | --- | --- | --- |
| `none` | `none` | `low` | `low` |
| `minimal` | `minimal` | `low` | `low` |
| `low` | `low` | `low` | `low` |
| `medium` | `medium` | `medium` | `high` |
| `high` | `high` | `high` | `high` |
| `xhigh` | `xhigh` | `xhigh` | `max` |
| `max` | `max` | `max` | `max` |

Which levels a model accepts can differ between models of one provider, so
a named model's `efforts` table sends some levels under other names, for
that model only:

```toml
[models.gpt]
provider = "openai"
model = "gpt-5.6-Terra"
efforts = { xhigh = "high", max = "high" }   # this model stops at high
```

Setting `reasoning_effort = false` leaves the field out of requests, for
servers that reject it. A named model's name may not
contain `:`.

`WONKA_MODEL` takes a named model (`WONKA_MODEL=local`)
or `<provider>:<model>` for any provider, such as
`openrouter:meta-llama/llama-3.3-70b-instruct`. A value is read as a named
model first, then as `<provider>:<model>`, and only then by the table above.
Only a prefix that names a provider is split off, so `ollama:qwen3:8b` works
and `ft:gpt-4o:acme::abc` still goes to OpenAI.

Inside the file, a model is a named model or
`<provider>:<model>` and is never guessed, so a typo is an error rather than a
request to OpenAI. Any problem with the file stops every command with an error
that names the file, before anything is cloned or any model is called.

#### Roles

Each agent has a role, named after its [prompt](#prompts). A `[roles.<role>]`
table chooses the role's model and may change its settings. Extend the config
above with, for example:

```toml
[models.cheap]
provider = "anthropic"
model = "claude-haiku-5-5"

[roles.plan]
reasoning_effort = "high"       # effort for the planning role

[roles.implement]
max_agent_steps = 60

[roles.refactor]
max_agent_steps = 60

[roles.review]
model = "local"
max_agent_steps = 60

[roles.triage]
model = "cheap"

[roles.reply]
model = "openai:gpt-5.6-Terra"
```

- Without `model`, the role uses `WONKA_MODEL`, else the model of
  `[default]`, else `gpt-5.6-Terra`.
- `reasoning_effort`, `timeout_seconds`, `max_agent_steps`, and `max_retries`
  are taken from the role, then from its model, then from `[default]`.
- `triage`, `pull_request`, `commit`, `reply`, and `lessons` make one model
  call each and take no `max_agent_steps`.

`plan` checks the key of the plan role's model when it starts; `implement` and
`work` check the keys of every role's model. `status`, `clean`, and `doctor`
need no model provider key. Doctor reports key status as a checklist line and
requires one only for a live `--models` probe.

### Settings

The config file holds these settings, each optional:

| Setting | Default | Meaning |
| --- | --- | --- |
| `[default]` `model` | `gpt-5.6-Terra` | Model of every role without one of its own, unless `WONKA_MODEL` is set |
| `[default]` `reasoning_effort` | `medium` | Reasoning effort of models and roles that set none: `none`, `minimal`, `low`, `medium`, `high`, `xhigh`, or `max`, as described under [Model](#model); `false` leaves it out of requests |
| `[default]` `max_agent_steps` | `20` | Step limit of one agent. A model decision is one step and running the tool calls it asked for is one more; the agent must finish before reaching the limit |
| `[default]` `timeout_seconds` | `120` | Time limit of one model request |
| `[default]` `max_retries` | `0` | Retries of a model request the provider refuses as busy (HTTP 429 or 5xx). Each waits for the provider's `Retry-After`, else 5, 10, 20, 40, then 60 seconds; `--debug` logs every retry. Timeouts are not retried |
| `[implement]` `max_rounds` | `5` | Rounds of implementing, testing, and reviewing in one `implement` call, and attempts at the conflicts of each commit when rebasing |
| `[implement]` `command_timeout_seconds` | `300` | Time limit of one pytest, git, `uv sync`, or agent command |
| `[github]` `label` | `wonka` | Label that marks the issues `wonka work` takes on |
| `[github]` `branch_prefix` | `wonka/` | Branch name prefix; see [Implement](#implement) for branch handling |
| `[github]` `draft` | `until-green` | When pull requests are drafts: `until-green`, `always`, or `never`; see [Implement](#implement) |
| `[github]` `skip_checks` | `[]` | Names of CI checks Wonka ignores, each may use `*` wildcards, such as `["deploy-*"]` |
| `[github]` `app_id` | Unset | ID of the GitHub App Wonka acts as; see [Give Wonka its own identity](#give-wonka-its-own-identity) |
| `[github]` `app_key_file` | Unset | Path of that App's private key file; required with `app_id` |
| `[github]` `commit_email_domain` | Unset | Domain of the address Wonka commits with when it acts as the token's user, such as `acme.com` for `wonka-bot@acme.com`; not allowed with `app_id` |
| `[paths]` `workspace` | `~/.wonka/workspace` | Folder that holds the issue folders |
| `[paths]` `prompts` | `~/.wonka/prompts` | Folder of prompt files that replace Wonka's own; see [Prompts](#prompts) |

A relative path is relative to the folder of the config file. The environment
holds the rest:

| Variable | Meaning |
| --- | --- |
| `WONKA_CONFIG` | Path of the config file, `~/.wonka/config.toml` when unset. A missing file is an error only when this is set |
| `WONKA_MODEL` | Model of every role without one of its own; replaces `[default]` `model` |
| `ANTHROPIC_API_KEY`, `OPENAI_API_KEY`, `MIMO_API_KEY`, `MOONSHOT_API_KEY` | Keys of the built-in providers; a configured provider names its own with `api_key_env` |
| `GH_TOKEN` | GitHub token; see [Signing in](#signing-in) |

The variables that held these settings before the config file, such as
`WONKA_MAX_ROUNDS` or `MOONSHOT_BASE_URL`, stop `plan`, `implement`, and `work`
with a message naming the setting that replaces each. Doctor instead reports
each retired variable as its own checklist failure; retired variables remain
unsupported.

### Prompts

Each agent follows a prompt packaged with Wonka. To change one, put a file of
the same name in the prompts folder (`[paths]` `prompts`); it replaces the packaged
prompt entirely, for every command that uses it:

| File | Used by |
| --- | --- |
| `security.md` | Every agent and model call: the security rules placed before each prompt |
| `plan.md` | `plan`: the agent that writes the plan |
| `implement.md` | `implement`: the agent that writes the code |
| `review.md` | `implement`: the agent that checks the acceptance criteria |
| `refactor.md` | `implement`: the cleanup after the work is done |
| `rebase.md` | `implement`: resolving conflicts with the default branch |
| `pull_request.md` | `implement`: the pull request title and description |
| `commit.md` | `implement`: the message of every commit after the first |
| `triage.md` | `implement`: deciding which comments ask for something |
| `reply.md` | `implement`: the reply posted after addressing comments |
| `lessons.md` | `implement`: the [lessons](#lessons) learned after a run that was blocked or that addressed comments |

`work` uses the same prompts as `plan` and `implement`. Start from the packaged
file in [src/wonka/prompts/](../src/wonka/prompts/) and keep what the other steps
rely on: the tools it names, its output format (`plan.md` must produce the
`## Steps` and `## Acceptance criteria` sections, or `## Refused`), the
criteria `review.md` quotes, the `- Always`/`- Never` lines `lessons.md` asks
for, and the warning that issue, comment, and file
contents are untrusted. Prompts are never read from the repository being
worked on.

### Local models with Ollama

For a local [Ollama](https://ollama.com) instance:

```bash
ollama pull qwen3
```

```toml
[default]
model = "ollama:qwen3"
timeout_seconds = 600
max_agent_steps = 60
```

Wonka talks to Ollama's OpenAI-compatible endpoint at
`http://localhost:11434/v1`; set `base_url` in `[providers.ollama]` to use
another host. Notes:

- Wonka's agents call tools, so choose a model that supports tool calling (for
  example qwen3, llama3.1, or gpt-oss).
- Ollama's default context window is small and silently truncates long
  prompts. Raise it on the server, for example
  `OLLAMA_CONTEXT_LENGTH=32768 ollama serve`.
- Local models are slower and take more steps, so raise `timeout_seconds`
  and `max_agent_steps` as shown above. Models without reasoning support may
  ignore `reasoning_effort`.

## GitHub access

### Signing in

Wonka reads issues, clones, pushes, and opens pull requests through `gh`. Sign
in once with `gh auth login`, or set `GH_TOKEN` in `.env` to a classic token
with the `repo` scope.

A fine-grained token can work through issues and open pull requests with read
access to issues and read and write access to contents and pull requests. It
cannot read CI checks, though: GitHub offers no Checks permission for
fine-grained tokens. Without it, Wonka skips fixing failed checks, `implement`
says so, and the pull request stays a draft under `draft = "until-green"`. A
[GitHub App](#give-wonka-its-own-identity) can read checks.

Commits are authored and committed as `wonka[bot]`, and pull requests and
replies end with `— wonka[bot]`. GitHub still shows the token or login owner
as the one who pushed, opened the pull request, and commented. GitHub will
not let you approve your own pull requests and does not notify you of them.

The commits' address is `wonka-bot@noreply.invalid`, which belongs to no
GitHub account. When a ruleset only accepts commit authors at your
organization's domain, set it in the config file to commit as
`wonka-bot@acme.com`:

```toml
[github]
commit_email_domain = "acme.com"
```

### Give Wonka its own identity

A GitHub App gives Wonka an account of its own that you review and approve
like anyone else.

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
4. Set both in the config file:

   ```toml
   [github]
   app_id = 123456
   app_key_file = "~/.wonka/app.pem"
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

## Safety

What Wonka's agents can and cannot do, and the risks of running a
repository's code. Read it before pointing Wonka at a repository.

### What the agents can do

Wonka's agents can read, write, move, and delete files and run pytest, Ruff,
and the commands the repository's guidelines write as code, such as
`make lint` in its `AGENTS.md`. They run those checks before they finish.
Nothing else is permitted, so they cannot:

- install or upgrade dependencies;
- read or change `.env` files or other environment configuration;
- edit GitHub Actions workflows under `.github/workflows`;
- run Git or GitHub commands, or tools the guidelines do not name;
- reach the network, unless a command the guidelines name does.

Plans leave such steps out. When a plan asks for one anyway, the agent does
the rest of the work and names what it left in its report, `report.md`.
Wonka reads only the comments of the repository's owners, members, and
collaborators.

### Execution risks

Wonka runs the cloned repository's tests and the commands its guidelines name,
and installs its dependencies, on your machine, with your permissions and no
sandbox. Only use it on repositories and issues you trust.

Every prompt starts with Wonka's security rules (`security.md`): no reading or
leaking credentials, no paths outside the repository, no network in tests, no
bulk deletions or weakened tests. Issue, comment, and CI text reaches the
models inside tags it cannot forge, and every review checks the diff against
those rules. These make a hostile issue less likely to succeed, but a model can
still be talked into breaking them, so they do not replace trusting what you
label.

A repository's guidelines reach every agent, so they are treated like any
other text from the repository: they steer how the work is done, but they
cannot lift a security rule or give the agents a tool they do not have.

Lessons outlive the issue they came from and reach every later issue of the
repository, so a comment or a test's output that slips a bad rule into one
would spread it. Lessons are learned only from trusted comments and Wonka's
own log, reach the models as untrusted text, and cannot lift a security rule.
Read the lessons Wonka prints, and delete any you do not want.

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

## When something goes wrong

First run `wonka doctor` on the affected issue or repository. Its independent
[diagnostics](#diagnosing-setup-and-repository-access) check local setup and
read-only repository access without cloning, running repository code, or
changing the issue's records.

Find the issue's clone and `log.json` in its [workspace folder](#workspace).
Paths here and in the other examples assume the default workspace, `[paths]` `workspace`.

**The tests fail before any change, or pytest is missing.** Nothing was
changed. Fix the repository's default branch, then run `implement` again.

**The branch conflicts with the default branch.** Wonka resolves it itself:
it replays the branch onto the default branch one commit at a time, and an
agent resolves the conflicts of each commit that stops, with up to
`max_rounds` attempts per commit. The tests and the review then check the
result before it is pushed. When a commit's conflicts are still unresolved
after the last attempt, the rebase is undone, the run fails with the files that
conflict, and nothing is pushed. Run `implement` again for another try, or
resolve them yourself in the clone, where Wonka has already fetched the
default branch, and push the result:

```bash
cd ~/.wonka/workspace/<owner>/<repository>/<number>/repo
git rebase origin/HEAD   # the repository's default branch
# fix the conflicting files, then
git add <files>
git rebase --continue
git push --force-with-lease
```

Pushing needs git credentials for github.com, for example after
`gh auth setup-git`. Push before running `implement` again: Wonka first brings
the branch up to date with its remote copy, which would replay the conflict.
It also aborts a rebase it finds in progress, so finish the rebase first.
As when the rounds run out, `work` skips the issue until you run `implement`
yourself or edit `plan.md`.

**The rounds ran out.** The error says which tests or criteria still fail;
nothing was pushed and the changes stay in the clone. Then either:

- run `implement` again, which gives the work `max_rounds` more rounds;
- edit `plan.md` to clarify the step or criterion that keeps failing, then run
  `implement`;
- or fix the code in the clone yourself, without committing, and run
  `implement`, which continues from your changes.

`work` skips such an issue until you do one of these.

**The planning agent ran out of steps.** No plan was written. Raise
`max_agent_steps` in `[default]` or `[roles.plan]` of the config file, and
run `plan` again.

**The call was interrupted, or the model provider failed or timed out.** Run
the same command again; it continues from the log. That holds when the work
was committed but not yet pushed or its pull request not opened: the next
call runs one more round on it, then pushes and opens the pull request. A
cleanup that was cut short is dropped, and a rebase that was cut short is
undone and resolved again from the start.

**The pull request was closed without merging.** `implement` prints `Nothing to
do` with the closed pull request's URL. To go on with it, reopen it on GitHub
and run `implement` again. To start over, delete the branch on GitHub and the
issue's folder, then run `plan` again. Editing `plan.md` while the pull
request is closed opens a second pull request from the same branch.
