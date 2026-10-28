# Wonka user guide

Everything about running and configuring Wonka beyond the first issue.

## Usage

### The repository's guidelines

Wonka follows the repository's guidelines: `AGENTS.md`, `CLAUDE.md`,
`CONTRIBUTING.md` (at the root, in `.github/`, or in `docs/`), and
`.github/copilot-instructions.md`. Every agent gets them, up to 20,000
characters in all. Plans, code, and documentation follow their rules, the
review checks every change against them, and the agents run the checks they
name, such as `make lint`. Commit messages and pull request titles follow
their format, else Conventional Commits, and end with the issue number, such
as `(#42)`.

### Plan

Running `plan` again replaces the plan. The review checks the work against the
plan's `## Acceptance criteria`, which keep any criteria the issue lists
except those that only ask for the tests, lint, or CI to pass: the review
cannot run commands to judge them, and CI checks them anyway.

An issue whose purpose breaks Wonka's security rules, such as reading
credentials, is mostly deletion, or has nothing to do with the repository,
gets a plan with only a `## Refused` heading and the reason, and
`plan` exits 1. `apply` will not carry it out unless you replace `plan.md`.

### Apply

The pull request opens once the tests pass and every acceptance criterion is
met. A cleanup of the code that keeps everything passing follows as a second
commit. Branches under `[github]` `branch_prefix` (`wonka/`) are Wonka's: it
rebases and force-pushes them, so keep no other work there. It never touches
other branches.

Wonka's branches start from the base branch and its pull requests target it:
the repository's default branch, or the one `[github]` `base_branch` names,
such as `develop`. A base branch the repository lacks stops `plan`,
`apply`, and `work` before any model is called. GitHub closes an issue
through `Closes #<number>` only when the pull request merges into the default
branch, so with another base branch the issue stays open after the merge.

With `[github]` `draft = "until-green"`, the default, the pull request stays a
draft until every check on its latest commit passes (apart from
`skip_checks`); a later call then marks it ready for review, which is when
GitHub notifies reviewers. A new run on a ready pull request turns it back
into a draft until its new commit is green. Once a person changes the draft
state, Wonka leaves it alone. `always` leaves every pull request a draft, and
`never` opens it ready. Work that stalled unfinished is always a draft.

The first time Wonka marks a draft ready, it squashes the branch into one
commit titled like the pull request and force-pushes it. Commits that follow
review stay separate on top, so reviewers see what changed since they looked.
A branch holding someone else's commit is not squashed. Set `[github]`
`squash = false` to keep every commit.

When the base branch moves ahead, Wonka rebases the branch onto it and
force-pushes the result. With `[github]` `branch_update = "merge"` it merges
the base branch into the branch instead, with a merge commit under its own
name, and pushes without force, so commits others pulled or reviewed stay as
they were. With `squash = false` too, the branch's history is never
rewritten; with `squash` on, it is force-pushed only once, when Wonka first
marks it ready. Switching from `merge` back to `rebase` replays the branch's
commits one by one, which may bring back conflicts that the merge commits had
resolved.

Run the same command again whenever something changed:

| Situation | What happens |
| --- | --- |
| Nothing changed | Prints the pull request URL |
| Every check passed on Wonka's commit | Marks the draft ready for review |
| New or edited comments | Addresses those that ask for something, pushes, replies in each file comment's thread and once in the conversation for the rest, and resolves threads as `resolve_threads` allows |
| CI checks failed on Wonka's commit | Fixes them from the checks' output and pushes, once per commit |
| CI checks still running | Says so and does nothing |
| The base branch conflicts with the branch | Resolves the conflicts, tests and reviews the result, and force-pushes |
| The base branch conflicts with work that stopped unfinished | Resolves the conflicts and runs the tests; when they pass, force-pushes and leaves the draft and its unmet criteria as they were, otherwise goes on as above |
| You edited `plan.md` | Applies the plan again on top of the existing work |
| The pull request is merged | Prints its merged status and URL and stops successfully |
| The pull request was closed without merging | Prints its status, URL, and recovery guidance and stops successfully; reopen it on GitHub and run again to continue |

Different issues can run at the same time, each in its own terminal.

Wonka reads comments from the repository's owners, members, and
collaborators. `[github]` `trusted_associations` narrows that, for example to
`["OWNER", "MEMBER"]`, and `trusted_logins` adds accounts whatever their role,
such as a review bot: `trusted_logins = ["coderabbitai[bot]"]`. A bot reviews
every push and Wonka pushes in answer, so after `[github]` `max_bot_runs`
(3) runs in a row started only by bots' comments, Wonka ignores bots on that
pull request until it addresses a person's comment or you edit the plan.
People's comments, CI failures, and conflicts are still handled meanwhile.
Lessons are learned only from people's comments.

Once it changed code for a comment on a file, Wonka resolves that comment's
thread when a bot started it, since bots track their own threads; people
resolve their own. `[github]` `resolve_threads = "always"` resolves every
thread Wonka changed code for, and `"never"` only replies. A thread whose
comment Wonka declined stays open. Resolving needs Pull requests read and
write access; without it Wonka prints the failure and goes on.

### Watching a run

`plan`, `apply`, and `work` print what they are working on:

```text
10:02:14 round 1: started because of plan
10:02:14 status: implementing
10:02:14 implementation agent: started, limit of 20 steps
10:03:02 status: testing
10:03:02 status: reviewing
```

A round is one try at the plan: the implementation agent changes the code,
the full test suite runs, and the review agent checks each acceptance
criterion. A round whose tests or review fail starts the next one, up to
`[apply]` `max_rounds`. Steps count the work inside one agent's
conversation: each model decision is a step, and so is running the tool calls
it asked for, up to the role's `[max_agent_steps]`. The `limit of 20 steps`
above applies to round 1's implementation agent, not to the whole run.

Add `--debug` for the full log: every `git` and `gh` command, tool call, test
result, review verdict, and commit. Follow a run in the issue's `log.json` as
it is written:

```bash
jq '{status, updated_at}' ~/.wonka/workspace/acme/widgets/42/log.json
```

`status` is the current phase, such as `implementing`, `testing`, or
`reviewing`; `runs` holds every round, test result, review verdict, and lesson.

### Token usage

`log.json` records the tokens of every model request, by model, as the
provider reported them: `usage` in each `planning` entry for a plan call, and
in each run the
`usage` of every round, review, refactor, and rebase attempt, plus
`model_calls` for single calls such as commit messages. `input_tokens`
includes cached tokens (`input_token_details.cache_read`), and `output_tokens`
includes reasoning tokens. Add them up with:

```bash
jq '[.. | objects | select(has("input_tokens"))]
    | {input_tokens: (map(.input_tokens) | add), output_tokens: (map(.output_tokens) | add)}' \
  ~/.wonka/workspace/<owner>/<repository>/<number>/log.json
```

`wonka status` shows the same totals for each issue, in its `INPUT` and
`OUTPUT` columns.
`wonka clean` keeps the logs, so both work after merging.

### Lessons

Wonka learns from what went wrong on a repository so later issues avoid it.
Each lesson is a line starting `- Always` or `- Never`, in
`~/.wonka/workspace/<owner>/<repository>/lessons/`:

- `implement.md`: from rounds whose tests or review failed and from failed CI
  checks, learned once the work publishes, or, for work that stopped
  unfinished, once `clean` or `apply` finds its pull request merged; a pull
  request closed without merging teaches nothing;
- `review.md`: from pull request comments that asked for a change.

At most three are added per run, each ending with its issue, such as `(#42)`.
Wonka prints how many it added and to which file; `--debug` prints each one. Every agent follows them, and the review checks the
review lessons as one more criterion. The files are yours to edit: Wonka reads
only the `- Always` and `- Never` lines, and keeps at most 40 per file. Delete
the lessons you do not want.

When a file has no room for three more, Wonka compiles its older lessons
before learning: one model call rewrites them as at most half as many, each
ending `(compiled)`, merging the ones that say the same thing. The newest 20
lessons Wonka learned, and every lesson you wrote (a line without `(#…)` or
`(compiled)`), stay as they are. The lessons it replaced are appended to
`implement.archive.md` or `review.archive.md` in the same folder, which no
agent reads; copy one back if it was lost. A compilation that is not all
valid lessons, or has too many, changes nothing.

### Work on every labelled issue

`wonka work <owner>/<repository>` works on that repository. Without one, it
works on the repositories that `[github]` `repositories` lists, in that
order, or, when that is unset, on every repository of `[github]` `org` that
your account can see, found with one issue search and taken by name. With
neither set, it exits 1 and names both settings.

It takes the open issues labelled `wonka` (`[github]` `label`), oldest first
within each repository, and takes the next action on each. A new issue is
planned, and its plan waits for a person's approval before it is implemented. With
`[github]` `require_approval = false`, a new issue is planned and implemented
in the same call, without a review of the plan, so label an issue only when it is
ready. A GitHub "blocked by" relationship makes an issue wait while any of its
blockers is open. Once every blocker is closed, whatever the reason, the next
`work` call processes it normally. A failure to read its blockers fails only
that issue. An issue whose last run failed, whose last two runs ended
unfinished, or whose plan is refused, is skipped until you edit its plan, run
`apply` yourself, or comment `/wonka apply`; until then `work` ignores its new pull request comments,
CI failures, and conflicts too. When bots are stopped on an issue's pull
request, `work` also takes the issue's label off and says so once on the pull
request; add the label back and comment to continue. To pause an issue,
comment `/wonka cancel`, or take its label off and add it back to resume. One
failed issue does not stop the others, and neither does a repository whose
issues cannot be listed; `work` exits 1 if any failed. When no repository has
a labelled issue, it says so once and exits 0.

On each issue it takes, `work` keeps one comment up to date, which it edits
in place: the issue's status, the plan (collapsed), each acceptance criterion
as met or unmet, the pull request once one is open, the end of the last
failure, and the command to run next. Editing a comment notifies no one, so
when you have to act (a plan to approve, a run that did not finish, a refused
issue, or a failure such as a failing baseline) Wonka also posts a short new
comment saying so, once each time.

Steer an issue with commands, written as the first line of a comment on the
issue or in its pull request's conversation:

| Command | Effect |
| --- | --- |
| `/wonka apply` | Approves the plan shown in the status comment and has Wonka carry it out. Run it again to try again after a run that did not finish, or to go on after `/wonka cancel` |
| `/wonka plan [guidance]` | Plans the issue again, taking the rest of the comment as guidance; clears any approval |
| `/wonka cancel` | Removes queued work, ends a running apply at a round boundary, and holds the issue until a later `/wonka apply` or `/wonka plan` |
| `/wonka help` | Replies with the list of commands |

Only the repository roles in `[github]` `trusted_associations` may command;
logins trusted only through `trusted_logins`, such as review bots, cannot.
Wonka reacts with 👀 when it picks up a command, then 👍 when it carried it
out, or 😕 with a reply saying why not. Commands are handled at the next
`work` call or webhook delivery; a running apply also checks for cancellation.
A `/wonka` line in a comment on a file or in a review summary is not acted on; Wonka replies once in the
conversation that commands go there. No `/wonka` comment ever reaches a model,
in `work` or in `apply`. An approved plan stays approved until `plan.md`
changes; editing it by hand needs a new `/wonka apply`. A `/wonka cancel`
refuses the `/wonka plan` and `/wonka apply` comments written before it that
Wonka has not acted on yet.

Cancellation lets the current round finish, then stops before another round,
commit, or push, even when that round passes. Implementation changes stay in
the clone. An interrupted conflict resolution is aborted; an unfinished
refactor is discarded when the next run starts. `wonka apply` run by hand
notices a cancel too, while the hold applies only to
`work` and `serve`.

With `[github]` `max_open_pull_requests` set, `work` keeps at most that many of
Wonka's pull requests open in the repository, draft or ready. At the limit, an
issue without an open pull request is neither planned nor implemented, and
`work` prints `Waiting:` for it; issues whose pull request is open still get
their comments, CI failures, and conflicts handled, since finishing them is
what frees a place. `apply` ignores the limit.

Run it from cron, wrapped in `flock` so calls do not overlap. Cron starts in
your home folder, where no project `.env` is found, so keep the keys in
`~/.wonka/.env`, which is read from any folder. With `[github]` `repositories`
set, one line covers them all:

```cron
*/10 * * * * flock -n /tmp/wonka-work.lock /home/ubuntu/.local/bin/wonka work >> /home/ubuntu/wonka-work.log 2>&1
```

#### Act on webhooks

`wonka serve` receives GitHub's webhook deliveries and takes the next action
on each issue they concern, the same one `work` takes, so a new label, a review
comment, a `/wonka` command, a finished CI run, or a push that makes a branch
conflict is acted on at once instead of at the next cron tick.

It listens on `[serve]` `address` (`127.0.0.1:8080`) for `POST /webhook` and
serves no TLS, so put it behind a reverse proxy or a tunnel that GitHub can
reach, such as `cloudflared tunnel --url http://127.0.0.1:8080`. Set
`WONKA_WEBHOOK_SECRET` in the environment or `.env` to the webhook's secret;
`serve` will not start without it, and refuses a delivery whose
`X-Hub-Signature-256` does not match with 401.

In the GitHub App's webhook settings, or a repository's **Settings →
Webhooks**, set the URL to `https://<your host>/webhook`, the content type to
`application/json`, the secret, and these events:

| Event | Issue whose next action is taken |
| --- | --- |
| Issues (`labeled` with `[github]` `label`) | That issue |
| Issue comments, on a labelled issue | That issue |
| Issue comments, pull request reviews, and pull request review comments, on a pull request from a branch under `[github]` `branch_prefix` | The issue the branch belongs to |
| Check suites (`completed`), for the head commit of such a pull request | The issue the branch belongs to |
| Pushes to the base branch | Every labelled issue with an open pull request, so conflicts are found |

Every other delivery gets 204 and does nothing. A delivery is answered at
once with 202, and its issues are acted on afterwards in the order they came,
up to `[serve]` `workers` issues at once (2), never one issue twice at once;
deliveries for an issue that is already waiting are merged, so a burst of
comments starts one action, and a `/wonka cancel` takes the issue's waiting
action off the queue. `serve` prints one line per delivery on stderr, and an
action that fails is printed without stopping the server.

`work` keeps working unchanged, so keep a cron entry, less often, to catch
what arrived while `serve` was down. Both take the issue's lock, so they
never work on the same issue at once.

#### On a server

`terraform/main.tf` creates one Ubuntu EC2 instance in the region's default
VPC with no IAM role and IMDSv2 only, so code under test cannot reach instance
credentials. `ssh_cidr`, the address allowed to SSH in, is required; `region`
(`us-east-1`), `public_key_path` (`~/.ssh/id_ed25519.pub`), `instance_type`
(`t3.small`), and `name` (`wonka`, for the key pair, security group, and
instance) are optional `-var`s:

```bash
terraform -chdir=terraform init
terraform -chdir=terraform apply -var ssh_cidr=203.0.113.7/32
```

Connect with the printed `ssh` command plus `-A`, so you can clone without
leaving a credential there, and install Wonka as on your own machine.

### Workspace

```text
~/.wonka/workspace/<owner>/<repository>/
  lessons/      # shared by every issue of the repository
  baseline      # base-branch tree whose tests last passed
  <number>/
    repo/       # the issue's clone, on its branch
    plan.md     # the plan
    log.json    # progress, state, and token usage
    report.md   # the latest implementation report
```

Deleting an issue's folder starts that issue from scratch. Deleting
`baseline` makes the next `apply` run the tests before any change again.

`status` reads only the local logs, so it works offline. It knows a pull
request was merged or closed only once `clean` has looked it up, so until then
it lists the issue with its last status, such as `pr_open`.

`clean` keeps `log.json`, `plan.md`, and `report.md`, and leaves open pull
requests, issues without one, folders in use, and GitHub branches alone.
Before it deletes the clone of unfinished work whose pull request merged, it
learns implement lessons from it with the `lessons` role's model; when that
fails, the clone stays and the next `clean` tries again. To delete the whole
folders, logs included:

```bash
wonka clean --purge
```

### Setting up

```bash
wonka setup
```

The guided first run starts by naming the files it writes, then asks in four
parts, with arrow-key menus that describe each choice:

1. **GitHub login**: your `gh` login, or a GitHub App's ID and key file,
   with the one the config file uses chosen first. Without a `gh` login it
   runs `gh auth login`, or leaves the login for later. Choosing `gh` over a
   configured App comments out `app_id` and `app_key_file`. Instead of `gh auth login`,
   `GH_TOKEN` in a `.env` can hold a classic token with the `repo` scope.
2. **Model**: the provider, the model, and the provider's key, hidden as you
   type. The key question says whether the key is already set.
3. **Pull requests**: when they stay drafts (`until-green`, `always`, or
   `never`), and the label for `wonka work`.
4. **Repositories**: the ones to create the label on, ticked from the
   repositories of `[github]` `repositories` and `org` (or your own), with
   **Other…** to type more.

Then it lists every change it will make and writes nothing until you confirm;
Ctrl+C before then leaves every file as it was. The settings go to the config
file, `~/.wonka/config.toml` or the one `WONKA_CONFIG` names, started from
`config.example.toml` when there is none, and the key to `~/.wonka/.env`,
started from `.env.example` and readable by you alone (mode 0600). Keys never
go in the config file. It ends with the local `wonka doctor` checks, offers
one small request to check the model and its key, and once all pass names the
`wonka plan` command to run next.

Running setup again shows each current value as the default, and an empty
answer keeps it. It changes only the settings you answer differently, each on
its own line, and keeps everything else in the file. When standard input or
output is not a terminal, setup asks the same questions as plain lines: a
choice by name or number, and repositories by number or name, separated by
spaces.

```bash
wonka setup --non-interactive --provider anthropic --model claude-opus-5-5 \
  --label wonka --draft until-green
```

writes the same files without prompting, taking the key from the environment
variable the provider names, here `ANTHROPIC_API_KEY`. It replaces what the
files hold without asking, so a server can run it again, and exits 1 naming
each missing value.

`plan`, `apply`, `work`, and `serve` run on a terminal offer to run setup when the
config file, the model's key, or a GitHub login is missing, then go on.
`~/.wonka/.env` is read after the `.env` found from the folder you run Wonka
in, so a nearer `.env` or a value already in the environment wins over it.
A variable left empty there, as `.env.example` leaves every key, does not.
`install.sh` runs `wonka setup` at the end on a terminal; without one it
prints one line telling you to run it yourself.

### Diagnosing setup and repository access

```bash
wonka doctor [issue-or-repository-url] [--models]
```

Checks local setup: `git`, `gh`, and `uv`, `.env` and the config file, the
GitHub identity, the workspace, prompt overrides, retired variables still set,
and each role's profile, model, effort, step limit, and key. With a URL it also checks
read access to the repository: issue and comments, pull requests, check runs,
clone access, and that `uv.lock` includes pytest. `--models` sends one small
request per model to prove the key, the model name, and tool calling work.

Each line is `PASS`, `FAIL`, or `NOT VERIFIED`, and a failure names what to
fix. It exits 1 if any line fails. Doctor redacts credentials, never clones or
runs repository code, and changes nothing. Push and pull request creation
always show `NOT VERIFIED`, since a read-only check cannot prove them.

## Configuration

Settings live in `~/.wonka/config.toml`, or the file `WONKA_CONFIG` names;
`config.example.toml` lists every one with its default. The environment holds
only secrets, `WONKA_CONFIG`, and `WONKA_MODEL`; an empty value in `.env`
counts as unset. Any problem with the config file stops every command before
anything is cloned.

### Model

`WONKA_MODEL` replaces `default` in `[roles]` for a one-off run, so it runs
every role the file does not list: `WONKA_MODEL=kimi-k3.1-pro wonka work
acme/widgets`. There, a bare model name picks its provider:

| Model name | Provider | Key |
| --- | --- | --- |
| `claude…` | Anthropic | `ANTHROPIC_API_KEY` |
| `mimo-…` | Xiaomi MiMo | `MIMO_API_KEY` |
| `kimi-…` or `moonshot-…` | Moonshot AI | `MOONSHOT_API_KEY` |
| `deepseek-…` | DeepSeek | `DEEPSEEK_API_KEY` |
| `ollama:…` | Local Ollama | None |
| Anything else | OpenAI | `OPENAI_API_KEY` |

`WONKA_MODEL` also takes a profile or `<provider>:<model>`. Inside the
config file, a model is always a profile or `<provider>:<model>`, never
guessed, so a typo is an error.

#### Config file

Three sections choose the models, each answering one question:

- `[profiles.<name>]`: a model and its tuning, with `provider`, `model`,
  `reasoning_effort`, `timeout_seconds`, `max_retries`, and `efforts`. Two
  profiles may run the same model with different tuning. A field a profile
  leaves out takes the built-in value: effort `medium`, 120 seconds, no
  retries.
- `[roles]`: the profile each role runs, one line per role, or
  `<provider>:<model>` with the built-in tuning. `default` covers every role
  not listed; without it, `gpt-5.6-Terra`.
- `[max_agent_steps]`: the step limit of each role, with `default` for the
  roles not listed.

Describe other servers (OpenRouter, vLLM, a company gateway) as providers:

```toml
[providers.openrouter]
api = "openai-chat"                        # or openai-responses, anthropic
base_url = "https://openrouter.ai/api/v1"  # required for openai-chat
api_key_env = "OPENROUTER_API_KEY"         # must end in _KEY, _TOKEN, or _SECRET

[profiles.opus-high]
provider = "anthropic"
model = "claude-opus-5-5"
reasoning_effort = "high"

[profiles.opus-low]
provider = "anthropic"
model = "claude-opus-5-5"
reasoning_effort = "low"

[profiles.qwen-coder]
provider = "openrouter"
model = "qwen/qwen3-coder"
reasoning_effort = false                   # leave the field out of requests
timeout_seconds = 600
max_retries = 3

[roles]
default = "opus-low"
plan = "opus-high"
review = "qwen-coder"
triage = "anthropic:claude-haiku-5-5"

[max_agent_steps]
implement = 60
refactor = 60
```

The key itself never goes in the file. `anthropic`, `openai`, `mimo`,
`moonshot`, `deepseek`, and `ollama` are built in; a table of the same name changes only
the fields it sets, so `[providers.moonshot]` with
`base_url = "https://api.moonshot.cn/v1"` serves keys issued in mainland China.

`reasoning_effort` takes `none`, `minimal`, `low`, `medium`, `high`, `xhigh`,
or `max` for every provider. Anthropic, Moonshot, and DeepSeek get their
nearest level, rounding up (Kimi K3 and DeepSeek V4 accept only `low`, `high`,
and `max`). A
profile's `efforts` table renames levels for that profile only, such as
`efforts = { xhigh = "high", max = "high" }`.

#### Roles

Each agent has a role, named after its prompt: `plan`, `implement`, `review`,
`refactor`, `rebase`, `triage`, `pull_request`, `commit`, `reply`, and
`lessons`. A role cannot change its profile's tuning: to run a role at another
effort, define another profile and point the role at it. `triage`,
`pull_request`, `commit`, `reply`, and `lessons` make a single call and take
no step limit. A review that reaches its step limit is followed, in the same
round, by a second review of only the criteria still without a verdict; the
round fails for an unfinished review only when that one leaves some without a
verdict too. `plan` checks the plan role's key at start, and `apply`,
`work`, and `serve` check every role's key; `status` and `clean` check none. `wonka doctor` lists each role with its
profile, model, effort, and step limit.

Configs from before profiles fail to load with a message that says where each
old setting goes: `[models.<name>]` is now `[profiles.<name>]`; `[default]`
`model` is `default` in `[roles]` and its `max_agent_steps` is `default` in
`[max_agent_steps]`; a `[roles.<role>]` table is one line in `[roles]`, its
`max_agent_steps` goes to `[max_agent_steps]`, and its other settings go in
the profile the role uses. `[implement]` is now `[apply]`, with the same
settings.

### Settings

| Setting | Default | Meaning |
| --- | --- | --- |
| `[roles]` `default` | `gpt-5.6-Terra` | Profile, or `<provider>:<model>`, of the roles not listed |
| `[roles]` `<role>` | `default` | Profile, or `<provider>:<model>`, the role runs |
| `[profiles.<name>]` `reasoning_effort` | `medium` | Effort the profile sends; `false` leaves it out |
| `[profiles.<name>]` `timeout_seconds` | `120` | Time limit of one model request |
| `[profiles.<name>]` `max_retries` | `0` | Retries of a request refused as busy (429, 5xx), waiting for `Retry-After` or 5 to 60 seconds; a 429 for a spent quota or credit is not retried |
| `[max_agent_steps]` `default`, `<role>` | `20`; `40` for `review` | Steps one agent may take; `default` sets `review` too |
| `[apply]` `max_rounds` | `5` | Rounds per call, and conflict attempts per commit |
| `[apply]` `command_timeout_seconds` | `300` | Time limit of one test, git, `uv sync`, or agent command |
| `[github]` `url` | `https://github.com` | Web address of the GitHub host issues and repositories live on |
| `[github]` `org` | Unset | Organisation or user whose repositories `wonka work` takes when given none |
| `[github]` `repositories` | Unset | `<owner>/<repository>` list `wonka work` takes when given none; wins over `org` |
| `[github]` `label` | `wonka` | Label of the issues `wonka work` takes |
| `[github]` `branch_prefix` | `wonka/` | Prefix of the branches Wonka owns |
| `[github]` `branch_update` | `rebase` | How a branch behind the base branch catches up: `rebase` or `merge` |
| `[github]` `base_branch` | Unset | Branch Wonka's work starts from and its pull requests target, such as `develop`; unset, the repository's default branch |
| `[github]` `draft` | `until-green` | `until-green`, `always`, or `never` |
| `[github]` `squash` | `true` | Squash the branch into one commit when Wonka marks it ready |
| `[github]` `require_approval` | `true` | `work` implements a new plan only after `/wonka apply`; `false` implements it in the same call |
| `[github]` `max_open_pull_requests` | Unset | Open pull requests at which `wonka work` starts no other issue |
| `[github]` `skip_checks` | `[]` | CI checks to ignore, `*` as wildcard, such as `["deploy-*"]` |
| `[github]` `trusted_associations` | `["OWNER", "MEMBER", "COLLABORATOR"]` | Repository roles whose comments Wonka reads; any non-empty list of these three |
| `[github]` `trusted_logins` | `[]` | Logins whose comments Wonka reads whatever their role, such as `["coderabbitai[bot]"]` |
| `[github]` `resolve_threads` | `bots` | Threads Wonka resolves after changing code for them: `bots`, `always`, or `never` |
| `[github]` `max_bot_runs` | `3` | Runs in a row started only by bots' comments, after which bots are ignored on that pull request |
| `[github]` `app_id`, `app_key_file` | Unset | The GitHub App to act as |
| `[github]` `commit_email_domain` | Unset | Commit as `wonka-bot@<domain>`; not with an App |
| `[serve]` `address` | `127.0.0.1:8080` | Host and port `wonka serve` listens on |
| `[serve]` `workers` | `2` | Issues `wonka serve` acts on at once; `1` takes them one at a time |
| `[paths]` `workspace` | `~/.wonka/workspace` | Folder of the issue folders |
| `[paths]` `prompts` | `~/.wonka/prompts` | Folder of prompt overrides |

Relative paths are relative to the config file. Variables that held settings
before the config file, such as `WONKA_MAX_ROUNDS`, are refused with the name
of the setting that replaces them.

### Prompts

A file in the prompts folder replaces the packaged prompt of the same name
entirely: `plan.md`, `implement.md`, `review.md`, `refactor.md`, `rebase.md`,
`pull_request.md`, `commit.md`, `triage.md`, `reply.md`, `lessons.md`,
`compile_lessons.md`, and `step_report.md`, which reports a round that ended
at the step limit. The security rules that come before every prompt cannot be
replaced; `wonka doctor` fails on a `security.md` in the folder. Start from
the file in `src/wonka/prompts/` and keep what the rest of Wonka relies on: the tools
it names, its output format (`## Steps` and
`## Acceptance criteria`, or `## Refused`, for `plan.md`), and the warning that
issue, comment, and file contents are untrusted.

### Local models with Ollama

```toml
[profiles.qwen]
provider = "ollama"
model = "qwen3"
timeout_seconds = 600

[roles]
default = "qwen"

[max_agent_steps]
default = 60
```

Wonka uses Ollama's OpenAI-compatible endpoint at `http://localhost:11434/v1`
(`base_url` in `[providers.ollama]` changes it). Choose a model with tool
calling, such as qwen3, llama3.1, or gpt-oss, and raise Ollama's small default
context, for example `OLLAMA_CONTEXT_LENGTH=32768 ollama serve`.

## GitHub access

### Tokens and commit identity

A token needs Issues read and write, for `work`'s status comment, notices,
replies, and reactions. A fine-grained token works except for CI checks, which
it cannot read: Wonka then skips fixing failed checks and, under
`until-green`, leaves the pull request a draft.

Commits are authored as `wonka[bot]` and pull requests and replies are signed
`— wonka[bot]`, but GitHub shows the token's owner as the one who pushed and
commented, and will not let that person approve the pull requests. Commits
use `wonka-bot@noreply.invalid`; set `[github]` `commit_email_domain` when a
ruleset requires your domain.

### Give Wonka its own identity

A GitHub App gives Wonka its own account, whose pull requests you review and
approve like anyone's.

1. Create it under **Settings → Developer settings → GitHub Apps → New GitHub
   App** (the organization's settings for an organization), with **Only on
   this account**. Turn **Webhook** off, unless `wonka serve` receives the
   App's deliveries; then set it as in "Act on webhooks". Grant repository permissions: Contents,
   Issues, and Pull requests read and write; Checks and Actions read. Add
   Workflows read and write only if GitHub refuses a push that brings in
   workflow changes.
2. Note the **App ID** and generate a private key. Keep the `.pem` outside any
   repository, such as `~/.wonka/app.pem`, with `chmod 600`.
3. Install the App on the repositories Wonka works on.
4. Set both in the config file:

   ```toml
   [github]
   app_id = 123456
   app_key_file = "~/.wonka/app.pem"
   ```

Every request, clone, and push then uses a short-lived token of that
installation, limited to the one repository; `GH_TOKEN` is not used. Commits
are authored as `<app-slug>[bot]`. A wrong ID or key, or a repository without
the App, stops the command before anything is cloned. To require a review,
add a branch ruleset on the base branch with **Require a pull request
before merging** and one approval.

### GitHub Enterprise

Set `[github]` `url` to the host's web address, such as
`https://github.acme.com` for GitHub Enterprise Server or
`https://acme.ghe.com` for GitHub Enterprise Cloud with data residency. Issue
URLs must then be on that host, and one install works with that host only.
Sign in with `gh auth login --hostname github.acme.com`, or set
`GH_ENTERPRISE_TOKEN` in `.env`; `GH_TOKEN` is for github.com only. Once
`url` is set, `wonka setup` checks and offers the login for that host, and
creates labels there.

A GitHub App works the same way there: create and install it on the
Enterprise host, as above, and set `app_id` and `app_key_file`. Its commits use
that host's noreply address.

## Safety

Wonka runs the repository's tests, the commands its guidelines name, and
`uv sync` on your machine, with your permissions and no sandbox. Its agents
cannot install dependencies, touch `.env` or `.github/workflows`, or run `git`
or `gh`, and security rules steer every prompt, but a hostile issue can still
talk a model into breaking them. So:

- Label only issues you trust, on repositories you trust. Only comments from
  the roles in `trusted_associations` and the logins in `trusted_logins`
  reach the models, and never Wonka's own.
- Trust a bot only with care. On a public repository anyone can mention a
  review bot and have it comment what they want, so a trusted bot lets anyone
  steer Wonka through it.
- For unattended `work`, list the repositories in `[github]` `repositories`.
  `[github]` `org` alone trusts every repository of the organisation your
  account can see, and everyone who can label an issue there. A GitHub App
  installed on chosen repositories limits that search the same way.
- Read the lessons Wonka prints, since they reach every later issue.
- Prefer `GH_TOKEN` or `GH_ENTERPRISE_TOKEN` to `gh auth login`: credential variables are withheld from
  the repository's code, but files in your home folder, such as a `gh` session
  or a GitHub App's key, are not.
- Install a GitHub App only where you trust Wonka, since its key acts on every
  repository it is installed on. If the key may have leaked, delete it under
  **Private keys**.

## When something goes wrong

Run `wonka doctor` on the issue or repository first. The issue's clone and
`log.json` are in its workspace folder.

**The tests fail before any change, or pytest is missing.** Nothing changed.
Fix the base branch and run `apply` again.

**The rounds ran out.** The error names the failing tests or criteria; nothing
was pushed and the changes stay in the clone. Run `apply` again for
`max_rounds` more rounds, edit `plan.md` to clarify what keeps failing, or fix
the code in the clone without committing and run `apply` to continue from
it. `work` skips the issue until you do one of these.

**A round changed no file.** Wonka stops early, since more rounds would most
likely fail the same way, often on something its tools may not do, such as
writing a workflow file. It pushes the work and opens a draft pull request
that lists what still fails, and the command exits 1. Comment on the pull
request to have Wonka try again, edit `plan.md`, or finish the work yourself.
It stays a draft until a later run finishes the work or you mark it ready.

**The branch conflicts with the base branch.** Wonka resolves conflicts one
commit at a time, or all at once for a merge, with up to `max_rounds`
attempts each. When it cannot, it undoes the rebase or merge and pushes
nothing. Run `apply` again, or resolve it in
the clone, push, and then run `apply`:

```bash
cd ~/.wonka/workspace/<owner>/<repository>/<number>/repo
git rebase origin/HEAD   # origin/<base_branch> when it is set
# fix the conflicting files, then
git add <files>
git rebase --continue
git push --force-with-lease
```

With `branch_update = "merge"`, merge instead:

```bash
git merge origin/HEAD   # origin/<base_branch> when it is set
# fix the conflicting files, then
git add <files>
git commit --no-edit
git push
```

Pushing needs git credentials, for example after `gh auth setup-git`. Finish
and push the rebase first: Wonka aborts a rebase in progress and would replay
an unpushed one.

**An agent ran out of steps.** Raise its role's limit in `[max_agent_steps]`,
such as `plan = 40`, and run the command again.

**The call was interrupted, or the provider failed or timed out.** Ctrl+C
stops any command with exit code 130. Run the same command again; it
continues from the log, and pushes and opens the pull request if that had not
happened yet.

**The pull request was closed without merging.** `apply` prints `Pull
request closed without merging: <url>. Reopen it on GitHub to continue the
work, or delete the issue's folder and branch to start over.` and exits 0.
Reopen it on GitHub and run `apply` to continue the same work, or delete
the issue's folder and branch and run `plan` to start over.
