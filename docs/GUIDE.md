# Wonka user guide

How to get Wonka working on your repository, what it can do, and how to change
how it behaves.

## 1. Get started

### 1.1 First steps

You need Wonka installed and a repository that meets the requirements; the
README lists both. Then:

1. **Configure it.** `wonka setup` asks for your GitHub login and your model,
   and checks the result.
2. **Try one issue** by hand, as the README shows: check the repository,
   then plan and apply the issue.
3. **Turn it on for everyone** as [Run Wonka for your team](#7-run-wonka-for-your-team)
   says.

### 1.2 Find what you need

| You want to | Read |
| --- | --- |
| Understand the terms Wonka uses | [How Wonka works](#2-how-wonka-works) |
| Change a plan, or see why an issue was refused | [Plan an issue](#4-plan-an-issue) |
| Choose when pull requests leave draft, or merge small ones automatically | [Pull requests](#5-pull-requests) |
| Have Wonka answer reviews, CI failures, and conflicts | [Follow up on a pull request](#6-follow-up-on-a-pull-request) |
| Run Wonka unattended, and steer it with `/wonka` commands | [Run Wonka for your team](#7-run-wonka-for-your-team) |
| Approve the packages a plan needs | [Approving packages](#8-approving-packages) |
| Run it on a server, in a container, from cron, or on webhooks | [Host Wonka](#9-host-wonka) |
| Teach it about your repository | [Lessons](#10-lessons) |
| See progress and what an issue cost | [Track the work](#11-track-the-work) |
| Upgrade, clean up, or debug an issue's clone | [Workspace](#12-workspace) |
| Know what Wonka keeps of your code and records, and for how long | [Data Wonka keeps](#13-data-wonka-keeps) |
| Know the risks before you turn it on | [Safety](#14-safety) |
| Have your own coding agent manage Wonka | [Skills for your own agents](#15-skills-for-your-own-agents) |
| Use another model, or look up a setting | [Configuration](#16-configuration) |
| Let a repository choose its own settings | [A repository's own settings](#1620-a-repositorys-own-settings) |
| Know how Wonka installs, tests, and lints your code | [Toolchains](#17-toolchains) |
| Give Wonka its own account, or use GitHub Enterprise | [GitHub access](#18-github-access) |

When a command fails, see the FAQ.

### 1.3 Short flags and hidden commands

- A short flag runs its command with the arguments after it, so
  `wonka -p <issue> --edit` is `wonka plan <issue> --edit`:

  | Flag | Command |
  | --- | --- |
  | `-p` | `plan` |
  | `-a` | `apply` |
  | `-w` | `work` |
  | `-s` | `status` |
  | `-d` | `doctor` |
  | `-u` | `usage` |

- A short flag comes first, on its own: `wonka -p plan <issue>` and
  `wonka -p -a <issue>` fail naming both. `-h` and `-v` keep their meaning.
- `wonka --help` shows each short flag beside its command, such as `plan, -p`.
- `wonka --help` leaves out `db` and `clean`. Each still runs, shows its own
  `--help`, and completes on Tab:
  - the schema upgrades itself, so `db` is only for downgrades and repairs,
    as [Change the schema by hand](#1231-change-the-schema-by-hand) says;
  - `clean` is for a clean-up by hand and for `--purge`, since a `work`
    pass cleans up once a day, as [Clean up](#124-clean-up) says.

### 1.4 Name an issue or a repository

- A command that takes an issue takes `<owner>/<repository>#<number>`,
  `<owner>/<repository>/<number>`, or the issue's URL, such as
  `https://github.com/acme/widgets/issues/42`.
- A command that takes a repository takes `<owner>/<repository>`, or its URL
  with or without `.git`.
- Both are on the host `[github]` `url` names, github.com by default, as
  [GitHub access](#18-github-access) says. A URL on another host is refused,
  and the error names both.
- `acme/widgets#42` needs no quotes in bash or zsh, since `#` starts a
  comment only at the start of a word. Quote it in zsh with `EXTENDED_GLOB`
  set: `wonka plan 'acme/widgets#42'`.

## 2. How Wonka works

Wonka plans an issue, implements the plan, tests and reviews its own work, and
opens a pull request. Every call works out what to do next from GitHub and its
own records, so you can stop and run a command again at any time.

### 2.1 Plans, runs, rounds, and steps

- **Plan**: what Wonka will do for an issue, with the acceptance
  criteria its work is reviewed against.
- **Run**: one call of `apply` that changes the work, such as carrying out the
  plan or addressing review comments. A run is made of rounds.
- **Round**: one try at the plan. The implementation agent changes the code,
  the full test suite runs, and the review agent checks each acceptance
  criterion. A round whose tests or review fail starts the next one, up to
  `[apply]` `max_rounds`. A run that changed no file keeps the review that
  already passed the same plan, and reviews only what a rebase brought.
- **Step**: the unit of an agent's work inside its own conversation. Each model
  decision is a step, and so is running the tool calls it asked for. An agent
  may take up to its role's `[max_agent_steps]`, within `[apply]`
  `agent_timeout_seconds`.
- **Action**: what `work` or `serve` does next for an issue: plan it, carry
  out its plan, follow up on its pull request, or wait.

### 2.2 The repository's guidelines

Wonka follows the repository's guidelines:

- `AGENTS.md`, `CLAUDE.md`, and `CONTRIBUTING.md`, at the root, in `.github/`,
  or in `docs/`;
- `.github/copilot-instructions.md`.

Every agent gets the guidelines and an index of the
[skills](#23-the-repositorys-skills), up to 20,000 characters in all; the section
says when it is cut.

- Plans, code, and documentation follow their rules, and the review checks
  every change against them.
- The agents run the checks they name, such as `make lint`.
- Commit messages and pull request titles follow their format, else
  Conventional Commits, and end with the issue number, such as `(#42)`.
- A guideline that is a link, or sits under a linked folder, is left out.

### 2.3 The repository's skills

Wonka also uses the repository's Agent Skills (<https://agentskills.io>): each
folder under `.agents/skills/` or `.claude/skills/` with a `SKILL.md` whose
`name` is the folder's and that has a `description`.

- The index every agent gets holds each skill's name and description. An agent
  reads a skill's `SKILL.md` and files when its task needs them.
- A `SKILL.md` that is a link, or sits under a linked folder, is left out.
- When both folders hold a skill, its `.agents/skills/` copy wins.
- A skill's `allowed-tools` lets agents run what its `Bash(<command>)` entries
  name, and with `Bash(<prefix>:*)`, any command that starts with the prefix's
  words. Its other entries, such as `Read`, are ignored.
- No configuration turns skills off: they are trusted as much as the
  `AGENTS.md`.

## 3. Set up in detail

### 3.1 Run setup

```bash
wonka setup
```

#### 3.1.1 What setup asks

The guided first run names the files it writes, then asks in five parts, with
arrow-key menus that describe each choice:

1. **GitHub login**: your `gh` login, or a GitHub App's ID and key file, with
   the one the config file uses chosen first.
   - Without a `gh` login it runs `gh auth login`, or leaves the login for
     later.
   - Choosing `gh` over a configured App comments out `app_id` and
     `app_key_file`.
   - Instead of `gh auth login`, `GH_TOKEN` in a `.env` can hold a classic
     token with the `repo` scope.

2. **Model**: the provider, the model, and the provider's key, hidden as you
   type. The key question says whether the key is already set.
3. **Pull requests**: when they stay drafts (`until-green`, `always`, or
   `never`), and the label for `wonka work`.
4. **Repositories**: the ones to create the label on, ticked from the
   repositories of `[github]` `repositories` and `org` (or your own), with
   **Other…** to type more.
5. **Background**: whether systemd runs `wonka work` on a timer, and
   `wonka serve` too once `~/.wonka/.env` sets `WONKA_WEBHOOK_SECRET`. The
   default, `skip`, changes nothing. With neither `[github]` `repositories`
   nor `org` set, choosing to run `work` writes the repositories of part 4 as
   `repositories`. Setup says why instead of asking
   when the units cannot run: Wonka is not installed at `~/.local/bin/wonka`,
   `WONKA_CONFIG` names another config file, no repositories are known, or the
   host has no systemd. It also leaves a crontab that runs `wonka work` alone.

#### 3.1.2 What setup writes

Then it lists every change it will make and writes nothing until you confirm;
Ctrl+C before then leaves every file as it was.

| File | Holds | Started from |
| --- | --- | --- |
| `~/.wonka/config.toml`, or the one `WONKA_CONFIG` names | The settings | `config.example.toml` |
| `~/.wonka/.env`, readable by you alone (mode 0600) | The key; keys never go in the config file | `.env.example` |
| `profiles/example.toml` beside the config file, only when the `profiles` folder is missing | Commented-out profiles, which add none until you copy them | `profiles/example.toml` |

After writing the config file, or finding nothing to change, it says that
every role runs the model you chose, and names the `profiles` folder where
[Profiles](#164-profiles), named in `[roles]`, give a role its own model and
tuning. A missing folder is a change it lists before writing; it never
replaces a file already in that folder.

It installs Tab completion for your shell, as
[Shell completion](#34-shell-completion) says, then ends with the local
`wonka doctor` checks and offers one small request to check the model and its
key. Once all pass, it names the `wonka plan` command to run next.

#### 3.1.3 Run setup again

Each current value is the default, and an empty answer keeps it. Setup changes
only the settings you answer differently, each on its own line, and keeps
everything else in the file.

#### 3.1.4 Set up without prompts

When standard input or output is not a terminal, setup asks the same questions
as plain lines: a choice by name or number, and repositories by number or name,
separated by spaces.

On a server, this writes the same files without prompting:

```bash
wonka setup --non-interactive --provider anthropic --model claude-opus-5-5 \
  --label wonka --draft until-green
```

It takes the key from the environment variable the provider names, here
`ANTHROPIC_API_KEY`. It replaces what the files hold without asking, so a
server can run it again, and exits 1 naming each missing value.

#### 3.1.5 When setup is offered

`plan`, `apply`, `work`, and `serve` run on a terminal offer to run setup when
the config file, the model's key, or a GitHub login is missing, then go on.
`install.sh` runs `wonka setup` at the end on a terminal; without one it prints
one line telling you to run it yourself.

### 3.2 Which .env file wins

1. A value already in the environment.
2. The `.env` found from the folder you run Wonka in.
3. `~/.wonka/.env`.

A variable left empty in the first two, as `.env.example` leaves every key, does
not win over `~/.wonka/.env`.

### 3.3 Check the setup

```bash
wonka doctor [issue-or-repository-url] [--models]
```

Each line is `PASS`, `WARN`, `FAIL`, or `NOT VERIFIED`, and a warning or a
failure names what to fix. It exits 1 if any line fails.

#### 3.3.1 What doctor always checks

- **Tools:** `git`, `gh`, and `uv`.
- **Configuration:** `.env` and the config file, the workspace, and prompt
  overrides.
- **GitHub:** the identity Wonka acts as.
- **Podman:** that `podman` is installed, and in a container that
  `CONTAINER_HOST` names the host's Podman socket.
- **Sandbox:** the runtime `[sandbox]` `runtime` names, when set; and Python's
  image, which must be one its registry lets this machine pull, and run without
  a network.
- **Leftovers:** the labelled sandbox containers a killed run left behind,
  which `wonka clean` removes.
- **Retention:** the one in force, as [Data Wonka keeps](#13-data-wonka-keeps)
  describes.
- **Package checks:** that this host reaches OSV, PyPI, the npm registry,
  Go's module proxy, checksum database, and index, and crates.io's index,
  unless `[dependencies]` `new_packages` is `never`.
- **Background services:** the systemd units, when installed: that they are
  active, start at boot without a login, match this version's, and do not run
  beside a crontab's `wonka work`.
- **Roles:** each role's profile, model, effort, step limit, and key.

#### 3.3.2 What doctor checks with a URL

- **Read access:** issue and comments, pull requests, check runs and commit
  statuses, and clone access.
- **Issue rights:** that the token may create issues, sub-issues, and
  blocked-by links: issues turned on, and Issues write for an App or at least
  the triage role for a user.
- **The base branch.**
- **The detected toolchain's files**, or that the repository's section names
  its commands:
  - Python: `uv.lock` includes pytest;
  - Go: `go.sum` or `go.mod` is readable;
  - Rust: `Cargo.lock` is committed, failing for a `Cargo.toml` without it;
  - Node: `package.json` has a test script.
- **Other folders:** the toolchain of each top-level or listed folder, and the
  image each one resolves to.
- **Languages:** a warning for a language no toolchain runs.

#### 3.3.3 What doctor checks with --models

One small request per model, proving the key, the model name, and tool calling.

#### 3.3.4 What doctor leaves alone

Doctor redacts credentials, never clones or runs repository code, and changes
nothing but creating the workspace folder when it is missing. Push and pull
request creation always show `NOT VERIFIED`, since a read-only check cannot
prove them.

### 3.4 Shell completion

Tab completes the commands, `db` actions, flags, and fixed flag values such as
`setup --provider` or `setup --draft=always`, for `bash`, `zsh`, or `fish`.
After a short flag such as `-p`, it completes as after its command.
The script holds them all, so Tab never starts Wonka. A flag already on the
line is not offered again, and only a flag that takes a local path, such as
`db --workspace`, completes file names: issues and repositories complete
nothing.

`wonka setup` installs the script for the shell `$SHELL` names, where the
shell loads it from when Tab first follows `wonka`, so opening a shell never
starts Wonka, and it edits no startup file:

| Shell | Installed to | Needs |
| --- | --- | --- |
| bash | `~/.local/share/bash-completion/completions/wonka` | the bash-completion package, loaded by `~/.bashrc` as most systems do |
| fish | `~/.config/fish/completions/wonka.fish` | nothing |
| zsh | `~/.zfunc/_wonka` | `fpath+=(~/.zfunc)` in `~/.zshrc`, before `compinit`; the install names the line when `~/.zshrc` lacks it |

`XDG_DATA_HOME` and `XDG_CONFIG_HOME` move the bash and fish folders. Every
`wonka` command rewrites an installed script that an upgrade made stale, and
installs none where setup installed none; when it cannot write the file, it
warns and goes on.

### 3.5 Uninstall

The installer installs Wonka with uv, so remove it with uv. Then delete
`~/.wonka`, which holds its settings, keys, and records, if you want them gone
too, and the completion file that [Shell completion](#34-shell-completion) names.
If systemd runs Wonka, stop and delete its units first:

```bash
systemctl --user disable --now wonka-serve.service wonka-work.timer
rm -f ~/.config/systemd/user/wonka-*
systemctl --user daemon-reload
uv tool uninstall wonka-factory
rm -rf ~/.wonka
```

## 4. Plan an issue

### 4.1 Write and edit a plan

`wonka plan <issue>` writes the plan, saves it in Wonka's database, and
prints it. `apply` carries out whatever the plan says, and running `plan` again
replaces it.

The plan is yours to edit: `wonka plan --edit <issue>` opens it in
`$VISUAL` or `$EDITOR` (`vi` without either) and saves it when the editor exits
successfully, unless you left it empty. Editing holds the issue, so no other
command works on it until the editor closes.

### 4.2 Acceptance criteria

The review checks the work against the plan's `## Acceptance criteria`. They
keep any criteria the issue lists, except those that only ask for the tests,
lint, or CI to pass: the review cannot run commands to judge them, and CI
checks them anyway.

### 4.3 Steps only you can do

A step the agents cannot do, under the limits in [Safety](#14-safety), is not
planned as work. The plan lists it under `## For a person`, and the pull request
description ends with that list, so you see what is left to do by hand.

A check that needs Docker or the network, which Wonka's sandbox lacks, is
planned as a CI job, such as one with a `services:` container, rather than left
to you to run; only the workflow edit is yours.

### 4.4 New packages

A plan may ask for Python, Node, Go, and Rust packages under `## Dependencies`,
and Wonka adds or updates them itself, as [Approving packages](#8-approving-packages) says.

They go under `## For a person` when `new_packages` is `never` or the folder has
an install command of its own.

- An issue that names a registry only by name, such as "from PyPI", means that
  toolchain's official public registry.
- For any other registry, or when it is unclear which one, the plan asks under
  `## For a person` for the registry's full URL, and asks Wonka for no package
  from it.
- A package wanted through an extra or a feature, such as `pyright[nodejs]`, is
  asked for by the name of the package that the extra adds.
- A plan that asks for a registry by name, such as `### PyPI`, is rejected.
- A request for a package already there in a version it allows changes nothing,
  so the issue stops before its first round; comment `/wonka plan <guidance>` to
  plan it afresh.

### 4.5 Refused issues

Wonka refuses an issue whose purpose:

- breaks Wonka's security rules, such as reading credentials;
- is mostly deletion;
- or has nothing to do with the repository.

The plan then holds only a `## Refused` heading and the reason, and `plan`
exits 1. `apply` will not carry it out unless you replace the plan with `--edit`.

### 4.6 Issues that need several pull requests

When the issue needs more than one pull request, the plan holds only a
`## Split` section, with one `### <title>` piece per pull request. `apply` will
not carry out a split; `work` files its pieces as sub-issues instead.

#### 4.6.1 What a piece holds

| Field | Holds |
| --- | --- |
| `Repository:` | The repository the piece changes |
| `Scope:` | What the piece does |
| `Acceptance criteria:` | What its work is reviewed against |
| `Agreements:` | What it shares with the other pieces, such as names, versions, or settings |
| `After:` | The pieces that must merge first |

A split whose piece names a repository Wonka may not change, lists no criteria,
or already names an issue, is not saved.

#### 4.6.2 How the pieces are filed

- Each piece becomes an issue of the issue's repository, without labels, whose
  text is the piece's section and a line `Part of <owner>/<repo>#<number>`.
- Each one is a GitHub sub-issue of the issue, and a piece with `After:` is
  blocked by the pieces it names.
- Wonka renames each piece's heading in the plan after its issue, such as
  `### Add the setting (acme/tracker#43)`. A piece named this way is never
  filed again, so a `work` that was interrupted files only the rest.

#### 4.6.3 How the pieces are worked on

- `work` and `serve` take the sub-issues of a labelled issue as if they were
  labelled, in parallel like any issues, under `--workers` and the open pull
  request limit. A piece waits only for its blockers.
- Each changes the repository its piece's `Repository:` names; a
  `wonka:<owner>/<repository>` label on it changes nothing.
- The issue's label is checked before each step of its sub-issues, so taking
  it off stops them too.
- A sub-issue Wonka filed follows only the issue's label: a `wonka` label on
  the sub-issue itself changes nothing.
- `/wonka plan <guidance>` on the issue plans it again only while none of its
  pieces is filed; after that, Wonka answers with its sub-issues. Comment on
  them instead.

#### 4.6.4 When the issue closes

- The issue's status comment lists each sub-issue with its repository, its
  state, and its pull request. Once every sub-issue is closed, Wonka closes
  the issue.
- A labelled issue with a labelled sub-issue that a person made, open or
  closed, is a tracker: `work` and `serve` skip it and say why, and work its
  sub-issues instead. Closing it is left to you.

### 4.7 Issues only a person can do

When everything the issue asks for is out of the agents' reach, such as
changing a CI workflow, the plan has no `## Steps` and lists the work under
`## For a person`.

- `apply` will not carry it out, unless the issue's pull request is still open:
  then it goes on with that.
- Do the work by hand and close the issue, or comment `/wonka plan <guidance>`
  to plan it again.

### 4.8 Issues already done

When the repository already does everything the issue asks for, the plan has no
`## Steps` and gives the evidence under `## Already done`.

- `apply` will not carry it out, and `work` closes the issue, showing the
  evidence in its status comment.
- An issue whose pull request is still open stays open, and its pull request
  goes on.
- If the issue is not done, reopen it and comment `/wonka plan <guidance>`:
  Wonka leaves a reopened issue open until a new plan.

## 5. Pull requests

`wonka apply <issue>` carries out the issue's plan. The pull request opens once the
tests pass and every acceptance criterion is met. A cleanup of the code that
keeps everything passing follows as a second commit.

Different issues can run at the same time, each in its own terminal.

### 5.1 Branches

#### 5.1.1 The branches Wonka owns

- Branches under `[github]` `branch_prefix` (`wonka/`) are Wonka's: it
  rebases and force-pushes them, so keep no other work there. It never
  touches other branches.
- The remote branch is the source of truth. You may push, amend, or
  force-push a Wonka branch, and the next run goes on from what you pushed,
  dropping whatever only Wonka's clone held.

#### 5.1.2 The base branch

- Wonka's branches start from the base branch, and its pull requests target
  it: the repository's default branch, or the one `[github]` `base_branch`
  names, such as `develop`.
- An issue can name its own base branch with a line of its own in its body,
  such as `Base: release-2.x`. It overrides `.wonka.yaml` and `[github]` for
  that issue alone. A line inside a fenced code block does not count.
- The issue's base is fixed when its plan is made. If the `Base:` line changes
  afterwards, Wonka keeps the base it planned on and says so in one comment on
  the issue.
- A base branch the repository lacks stops `plan`, `apply`, and `work` before
  any model is called.
- Webhook events for checks and pushes follow the configured base branch, not
  an issue's own.

#### 5.1.3 Closing the issue

GitHub closes an issue through the pull request's `Closes` line only when the
pull request merges into the default branch. Whatever the base branch, Wonka
closes an issue the merge left open the next time it looks at it, and only once,
so an issue you reopen stays open.

### 5.2 Drafts

`[github]` `draft` decides when a pull request is a draft:

| Value | Pull request |
| --- | --- |
| `until-green` (default) | Stays a draft until its latest commit is green, as [When a commit is green](#543-when-a-commit-is-green) explains; a later call then marks it ready for review, which is when GitHub notifies reviewers. A new run on a ready pull request turns it back into a draft until its new commit is green |
| `always` | Always a draft |
| `never` | Opens ready |

- Once a person changes the draft state, Wonka leaves it alone, and an idle
  call says so for a green draft.
- A change GitHub applied while answering Wonka with an error, such as an HTTP
  502, is still Wonka's.
- Work that stalled unfinished is a draft until it is finished.

### 5.3 Squashing

The first time Wonka marks a draft ready, it squashes the branch into one
commit titled like the pull request and force-pushes it. Commits that follow
review stay separate on top, so reviewers see what changed since they looked.

- A branch holding someone else's commit is not squashed.
- Set `[github]` `squash = false` to keep every commit.

### 5.4 Merging small pull requests

#### 5.4.1 Choose what Wonka merges

`[github]` `auto_merge` lets Wonka squash-merge its own small pull requests
instead of leaving every one to a person. It names the largest size Wonka
merges:

| Value | Merges |
| --- | --- |
| `never` (default) | None |
| `S`, `M` | Pull requests that [measure](#542-how-a-change-is-measured) at most that size |
| `yolo` | Pull requests of any size, even when the plan leaves steps `## For a person`. For `work` it is the same as `wonka work --yolo`; `serve` changes only what it merges |

It needs `[github]` `draft` to be `until-green`, the default. With `always` or
`never`, Wonka merges nothing and does not warn you, except that `work` with
`yolo` exits 1.

Wonka merges on the call after it marks the pull request ready, when its latest
commit is green and its change measures a size no larger than `auto_merge`.

#### 5.4.2 How a change is measured

The plan's `## Category` size does not count: Wonka measures the pull request's
files on each new commit, as the smallest size whose limits it fits:

| Size | Changed lines | Files | Modules |
| --- | --- | --- | --- |
| `S` | At most 99 | At most 3 | At most 1 |
| `M` | At most 300 | At most 8 | At most 2 |
| `L` | At most 800 | Any | Any |
| `XL` | More than 800 | Any | Any |

- **Changed lines** count both the lines the pull request added and those it
  deleted, as GitHub lists its files.
- **Tests** count toward no limit: a file under a `test`, `tests`, `spec`,
  `specs`, or `__tests__` folder, or one named as a test, such as
  `test_app.py`, `app_test.go`, `AppTest.java`, or `app.spec.ts`.

#### 5.4.3 When a commit is green

A commit is green when every check and commit status on it passed, apart from
`skip_checks`.

- A commit status counts as a check under its context, so a failed one holds the
  merge like a failed check, and `skip_checks` matches status contexts as it
  matches check names.
- A commit whose checks are all named in `skip_checks` counts as green.

#### 5.4.4 When a commit has no checks

A commit GitHub reports no checks for is not taken as green on that alone, since
either CI has not started or the repository has none.

- **The clone holds files under `.github/workflows`:** Wonka waits for CI, as it
  does for checks still running, and says a person has to act if its workflows
  do not run on pull requests.
- **Otherwise,** it marks the pull request ready, and merges it when
  `auto_merge` allows, only when the last run published cleanly on the pull
  request's latest commit:
  - its outcome is `published`;
  - it recorded no error or failure; a refactor Wonka reverted does not count;
  - its last test run exited 0;
  - its last review passed.

When one of those does not hold, Wonka prints the condition that blocks it and
records no refusal, so a later clean run can still mark it ready and merge it.

#### 5.4.5 When the base branch is broken

Wonka also holds the merge while the base branch's latest commit has a failed
check, or while it cannot read those checks, and tries again on a later call
once the branch is green. A check named in `skip_checks` does not count.

Since that holds every pull request, the one that repairs the branch waits for a
person to merge it.

#### 5.4.6 What is left to a person

Wonka leaves the pull request open, for a person, when:

- the plan has a `## For a person` section, since something is left to do;
- the change measures larger than `auto_merge`;
- a person changed the draft state;
- a reviewer's latest review asks for changes;
- the branch holds a commit Wonka did not write.

A merge GitHub refuses, such as one a branch protection rule blocks or one
whose branch moved since its checks passed, leaves the pull request open and
ends the command successfully; Wonka does not try that merge again.

#### 5.4.7 Through a merge queue

When the base branch requires a merge queue, Wonka adds the pull request to
the queue where it would have merged it, under the same conditions, and the
queue merges it with the method it is set to. A branch without a queue is
squash-merged as above.

- Wonka records the pull request as queued, and as merged only on a later
  call that finds GitHub reports it merged; that call closes the issue too.
- While it waits in the queue, Wonka starts no run for it and does not add
  it again; each call prints that it waits.
- A draft is never queued, and one a person turns into a draft while queued
  is left to them.
- When the queue takes it out, Wonka prints and records the reason GitHub
  gives. After a conflict or failed checks, the next run is told the reason,
  tests the branch brought up to date with the base branch, fixes what fails,
  and the new commit is queued. When it finds nothing to fix, or the queue
  took it out for another reason, such as a timeout, the same commit is
  queued again.
- Each head commit is queued at most twice; after that, and whenever a
  person took it out of the queue, it is left to a person.
- GitHub refusing to queue it is printed with GitHub's message, and, like a
  refused merge, not tried again.

## 6. Follow up on a pull request

Wonka does not stay running. Each call of `apply` looks at what changed and
acts on it, and `work` makes those calls for you.

### 6.1 What each call does

Run the same command again whenever something changed:

| Situation | What happens |
| --- | --- |
| Nothing changed | Prints the pull request URL |
| Every check passed on Wonka's commit | Marks the draft ready for review, and merges it when `auto_merge` allows |
| No checks ran on Wonka's commit | Goes by the run's log, as [When a commit has no checks](#544-when-a-commit-has-no-checks) explains, and prints the condition that blocks it |
| New or edited comments | Amends the plan's criteria when a person's comment overrules them, addresses those that ask for something, pushes, replies once in each file comment thread and once in the conversation for the rest, and resolves threads as `resolve_threads` allows |
| CI checks failed on Wonka's commit | Fixes them from the checks' output and pushes, once per commit |
| CI checks still running | Names them and does nothing |
| The base branch conflicts with the branch | Resolves the conflicts, tests the result, reviews what the update changed, fixes it only if either fails, and force-pushes |
| The base branch conflicts with work that stopped unfinished | Resolves the conflicts and runs the tests; when they pass, force-pushes and leaves the draft and its unmet criteria as they were, otherwise goes on as above |
| You edited the plan with `wonka plan --edit` | Applies the plan again on top of the existing work |
| The pull request waits in the merge queue | Prints that it waits, and does nothing |
| The merge queue took the pull request out | Prints why, then fixes and requeues it, as [Through a merge queue](#547-through-a-merge-queue) explains |
| The pull request is merged | Closes the issue if it is still open, prints the merged status and URL, and stops successfully |
| The pull request was closed without merging | Says how to recover, as the FAQ shows, and stops successfully |

### 6.2 Comments that change the plan

The review judges the work against the plan's acceptance criteria, so a comment
that overrules one would otherwise fail work that does what the comment asked.
Before a run, one model call reads what people wrote and may amend the plan.

#### 6.2.1 What can amend a plan

- **Comments** of people with a role in `[github]` `trusted_associations` may
  waive, reword, or add criteria. Bots and logins trusted only through
  `trusted_logins` cannot amend a plan.
- **An edit to the issue** after it was planned may waive or reword a criterion
  the issue no longer asks for, only when the issue's author has a trusted role.

To undo a change, edit the plan, which applies it again, or leave another
comment.

#### 6.2.2 What happens to an amended plan

- The plan keeps every change under `## Amended criteria`, and the pull request
  gets a comment listing them.
- Wonka does not merge a pull request whose plan was amended, whatever
  `auto_merge` says. Merge it yourself once you have read the changes.
- Comments that would waive more than half of the criteria, or leave none, change
  nothing: the pull request gets a comment suggesting `/wonka plan <guidance>`, and
  the run goes on with the plan as it was.

#### 6.2.3 What comments cannot change

- The security and guideline checks are not plan criteria, so a comment cannot
  amend them.
- A plan criterion about security, such as redacting tokens or checking
  permissions, stays whatever the comments say. The pull request gets a comment
  naming each such criterion and why it stays; this alone does not stop a merge.
  It is waived only when an edit to the issue removed the feature it guards,
  and the pull request's comment says so.
- When the review then fails a criterion that the issue or a comment
  contradicts, the unfinished work's notice says the plan disagrees with the
  issue and suggests `/wonka plan`, instead of listing it as work to do.

### 6.3 Keeping up with the base branch

| `[github]` `branch_update` | When the base branch moves ahead |
| --- | --- |
| `rebase` (default) | Rebases the branch onto it and force-pushes the result |
| `merge` | Merges it into the branch, with a merge commit under Wonka's name, and pushes without force, so commits others pulled or reviewed stay as they were |

- Wonka updates the branch only when it starts a run on it, such as for a
  comment, a failed check, or a conflict with the base branch. A pull request
  with nothing to do stays behind the base branch.
- With `merge` and `squash = false`, the branch's history is never rewritten;
  with `squash` on, it is force-pushed only once, when Wonka first marks it
  ready.
- Switching from `merge` back to `rebase` replays the branch's commits one by
  one, which may bring back conflicts that the merge commits had resolved.

### 6.4 Whose comments count

#### 6.4.1 Trusted authors

Wonka reads comments from the repository's owners, members, and collaborators.

- `[github]` `trusted_associations` narrows that, for example to
  `["OWNER", "MEMBER"]`.
- `[github]` `trusted_logins` adds accounts whatever their role, such as a
  review bot: `trusted_logins = ["coderabbitai[bot]"]`.
- Lessons are learned only from people's comments.

#### 6.4.2 Mentions and questions

- A pull request comment that opens by mentioning only bots in
  `trusted_logins`, such as `@coderabbitai review`, is for those bots, and
  Wonka leaves it alone. A comment that opens with a person's mention, or
  mentions a bot later in the text, is read as usual.
- A comment that @mentions Wonka's own account always gets a run and a
  reply, even one that seems to ask for nothing, such as a question about
  the pull request's state. Replies answer such questions from what keeps it
  a draft or unmerged: the draft setting, a person's change to the draft
  state, and the reasons a merge is left to a person.
- A question about how the feature works as a whole, such as "explain it
  from the user's point of view", is answered in the reply itself: a
  one-sentence answer, then a few bullets.

#### 6.4.3 Comments from bots

- A bot's edit to a comment Wonka already read does not make it new again; a
  person's edit does.
- A person's comment that links a CodeRabbit Verify scenario, whose page needs
  a CodeRabbit login, is read with that scenario's fix prompt from CodeRabbit's
  Verify comment on the same pull request, the newest run's. A link to a
  scenario that passed is read as it is.

A bot reviews every push and Wonka pushes in answer. So after `[github]`
`max_bot_runs` (3) runs in a row started only by bots' comments, Wonka ignores
bots on that pull request until it addresses a person's comment or you edit the
plan. People's comments, CI failures, and conflicts are still handled meanwhile.

### 6.5 Review threads

Once it changed code for a comment on a file, Wonka resolves that comment's
thread as `[github]` `resolve_threads` says:

| Value | Resolves |
| --- | --- |
| `bots` (default) | Threads a bot started, since bots track their own threads; people resolve their own |
| `always` | Every thread Wonka changed code for |
| `never` | None; Wonka only replies |

A thread whose comment Wonka declined stays open, and so does every thread in
a run that pushed no new commit. Resolving needs Pull
requests read and write access; without it Wonka prints the failure and goes
on.

### 6.6 Issues for later

While it implements a plan or addresses comments, Wonka may open an issue on
the repository instead of working around something:

- a **bug** it found outside the plan and cannot fix within it, such as a
  flaky test or a fault in other code;
- a **question** only a person can answer.

To have it track something for later, ask in an ordinary review comment, such
as "open an issue for the cache expiry, we'll look at it later". Wonka opens
the issue and links it in its reply.

- The issue is labelled `bug` or `question`; GitHub creates the label when the
  repository lacks it. By default it never gets the `wonka` label, so Wonka
  works on it only once you label it.
- With `[apply]` `work_filed_bugs = true`, a bug also gets the `wonka` label,
  so Wonka takes it on at once. A bug filed while working on an issue Wonka
  filed does not, so the chain stops there. A question never gets it.
- Its body follows the repository's `.github/ISSUE_TEMPLATE/bug.md` or
  `question.md`, keeping every `##` heading, or a few fixed headings without
  one. It ends with a link to the issue and pull request it came from.
- An open issue of the same kind and title is linked instead of opened again.
- One run opens at most `[apply]` `max_opened_issues` (3) issues.
- The pull request's description and the issue's status comment list the
  issues opened for later.

## 7. Run Wonka for your team

### 7.1 Start the work

`wonka work` takes the next action on every labelled issue, so nobody has to
run a command. People only label issues, review pull requests, and comment.

| Command | Takes |
| --- | --- |
| `wonka work` | The issues one at a time |
| `wonka work --workers N` | Up to `N` issues in the same pass, so a backlog clears faster |
| `wonka work --yolo` | Without `--workers`, one issue per CPU, at most 4, and finishes them without a person in the loop: it merges every green pull request whatever its size, and ignores `max_open_pull_requests` |

Each issue at once runs its own agent, so it spends tokens faster.

### 7.2 What `work` does with each issue

It takes the open issues labelled `wonka` (`[github]` `label`), oldest first
within each repository, and takes the next action on each.

First it records how each pull request it knows ended, merged or closed, once it
is no longer among the repository's open pull requests, which it lists anyway.
An issue a running step holds is left to the next call.

#### 7.2.1 New and blocked issues

- **A new issue** is planned and implemented in the same call, without a
  person reviewing the plan, so label an issue only when it is ready.
- **A blocked issue**, by a GitHub "blocked by" relationship, waits while any
  of its blockers is open. Once every blocker is closed, whatever the reason,
  the next `work` call processes it normally. A failure to read its blockers
  fails only that issue.
- **A repository at its daily token budget** starts no new step for the rest
  of that UTC day, and a running step stops at its next round boundary with
  no command. The first call after midnight UTC goes on by itself.

#### 7.2.2 Runs that did not finish

- **An issue whose last run did not finish** is resumed with the same plan at
  the next call. An issue is planned once; only `/wonka plan` plans it again.
- **A run that GitHub, a remote, or a model provider stopped for now**, after
  its retries, is logged as `unavailable` and is resumed at the next call. It
  does not count as a run that did not finish. After five in a row, the work
  waits for `/wonka apply`.
- **An issue whose work stopped unfinished**, because a second run in a row
  did not finish or a run published unfinished work, gets `wk-stuck`. What it
  did is pushed as a draft pull request whose description lists what is still
  unmet, and names the commit it judged:
  - From then on the conversation is on the draft: Wonka's notice goes there,
    and a person's comment on it resumes the work.
  - Until then `work` spends nothing on the issue; bots' comments, CI failures,
    and conflicts do not resume it.
  - A push to its branch by a person whose role or login Wonka trusts, as for
    comments, is checked once: Wonka runs the tests and review on the new
    commit, without changing or committing anything. Bots' pushes and Wonka's
    own are not checked.
  - When everything passes, the description says every criterion is now met
    at that commit, and the draft leaves draft as `[github]` `draft` says.
    Otherwise it lists only what is still unmet, at that commit.
  - With nothing to publish, there is no draft, and `/wonka apply` on the issue
    tries again.
- **An issue whose pull request stopped bots** keeps its label; `work` says
  so once on the pull request and answers bots again once it addresses a
  person's comment or a new plan.

#### 7.2.3 When the model account is out of credit

A run the model provider refused because the account is out of credit is logged
as `out_of_credit` and ends the `work` call with an error, so the next issues do
not start. The run does not count as unfinished.

- The status comment says the work is paused, and a notice says so once per
  outage when that comment was not just posted.
- Each later `work` call, and each action of `serve`, first sends the model that
  ran out one short request. While the provider still refuses it, it prints that
  the work is paused and stops without touching GitHub or any issue, so an
  outage adds one `out_of_credit` run however long it lasts.
- The first call or action the provider answers goes on by itself, as does one
  whose config no longer runs any role on that provider.

#### 7.2.4 A new plan

`/wonka plan <guidance>` starts afresh: the new plan, told why the old one
stopped, is carried out on a new branch, and the new pull request closes the
earlier one, saying it was superseded.

A new plan with nothing to code keeps the open pull request instead:

- Under one that leaves everything to a person or finds the issue done, Wonka
  goes on with the pull request, resolving conflicts, fixing CI, and answering
  comments, and does not close the issue while it is open.
- Under one that is refused or split, Wonka does no more work on it but still
  reads its commands and links it in the status comment, and a person closes it
  or comments `/wonka plan <guidance>`.

#### 7.2.5 Plans with nothing to code

- **A split plan** has its pieces filed as sub-issues, which Wonka works on
  under the issue's label, as
  [Issues that need several pull requests](#46-issues-that-need-several-pull-requests)
  says; the issue closes once all of them are closed.
- **A refused issue** gets `wk-stuck` and waits for `/wonka plan <guidance>`.
- **A plan only a person can carry out** gets `wk-stuck` and what to do by
  hand in its status comment, with a notice when that comment was edited, and
  `work` spends nothing on it until a person acts on it. `/wonka apply` is
  refused too.

#### 7.2.6 Pause an issue

Comment `/wonka cancel`, or take the issue's label off. Add the label back to
resume at the next `work` call or webhook delivery.

Removing the label stops the issue's next step from starting, whether a webhook
queued it or `work` listed it, and Wonka prints that it skipped the issue. It
does not stop an `apply` that is already running.

#### 7.2.7 When an issue fails

One failed issue does not stop the others, and neither does a repository whose
issues cannot be listed; `work` exits 1 if any failed. When no repository has
a labelled issue, it says so once and exits 0.

When GitHub stays unavailable after the retries, the pass stops early instead of
failing every issue, prints why, and exits 1; the next pass starts again. It stops
at once when a repository cannot be listed, and otherwise after two issues in a row
failed that way. Issues already running beside them finish first.

### 7.3 The status comment

On each issue it takes, `work` keeps one comment up to date, which it edits in
place:

- the issue's status;
- the reason the plan refuses the issue, if it does; nothing else of the
  plan is shown;
- the sub-issues a split's pieces were filed as, each with its repository,
  state, and pull request, or the pieces of an older split;
- what to do by hand, when the plan leaves everything to a person;
- the pull request, once one is open;
- the issues opened for later while working on it;
- the packages that wait for your approval, if any;
- why the last run stopped, when it did not finish, collapsed when the output
  is long;
- the command to run next.

Editing a comment notifies no one. So when you have to act, Wonka also posts a
short new comment saying so and linking to the status comment, once each time:

- a run that did not finish;
- a refused issue;
- an older split Wonka cannot file;
- a plan only a person can carry out;
- packages to approve;
- a failure, such as a failing baseline.

A status comment posted new notifies by itself, so it gets no such comment.

### 7.4 Status labels

Wonka also labels each issue it takes, so the issue list shows where each
one stands:

| Label | On the issue while |
| --- | --- |
| `wk-planned` | It has a plan, through every run and retry, and while its pull request is open |
| `wk-size-S`, `wk-size-M`, `wk-size-L`, `wk-size-XL` | Its pull request's change measures that size, as [How a change is measured](#542-how-a-change-is-measured) explains; before there is one, its plan's `## Category` gives it. Each new commit or plan may swap it |
| `wk-stuck` | It waits for a person to read the status comment: its plan refuses it, splits it in an older form Wonka cannot file, or leaves everything to a person; its plan needs packages that are not approved; its work stopped unfinished; or Wonka could not go on |
| `wk-base-broken` | Wonka's own marker issue says the base branch's latest commit has a failed check; your issues never carry it |
| `wk-cancelled` | It is held by `/wonka cancel`, until `/wonka apply` or `/wonka plan` |

- `wk-stuck` and `wk-cancelled` come off once Wonka works on the issue again.
  A refused issue, a split, or a plan only a person can carry out has nothing
  for Wonka to code, so it is never `wk-planned`.
- `wk-base-broken` is on a marker issue of its own, not on one of yours. Add
  `wonka` to it to hand the repair to Wonka, fix the failing check by hand, or
  close the marker issue. Wonka comments on it when the base branch still
  fails, and comments on and closes it once the branch is green again, unless
  it carries `wonka`.
- GitHub creates each label the first time Wonka puts it on.
- A label you take off stays off until it would come off and be put on again.
- `[github]` `status_label_prefix` sets the `wk-` prefix; `""` puts no
  labels on, and takes off the ones Wonka put on.

### 7.5 Commands

Steer an issue with commands, written as the first line of a comment on the
issue or in its pull request's conversation:

| Command | Effect |
| --- | --- |
| `/wonka apply` | Has Wonka try the plan again after its work stopped unfinished, addressing new review comments too, or go on after `/wonka cancel` |
| `/wonka plan [guidance]` | Plans the issue afresh, taking the rest of the comment as guidance, and implements the new plan on a new branch; its pull request closes the earlier one. A new plan with nothing to code keeps the open pull request |
| `/wonka allow [name...]` | Approves exactly the packages the status comment lists, while it asks for that, and accepts the failed checks and reports named; see [Approving packages](#8-approving-packages) |
| `/wonka cancel` | Removes queued work, ends a running apply at a round boundary, and holds the issue until a later `/wonka apply` or `/wonka plan` |
| `/wonka help` | Replies with the list of commands |

#### 7.5.1 How commands are handled

- **Who may command.** Only the repository roles in `[github]`
  `trusted_associations`; logins trusted only through `trusted_logins`, such
  as review bots, cannot.
- **Acknowledgement.** Wonka reacts with a 👍 to each command, and once to
  each comment by a trusted author that @mentions its account, on the issue
  or in its pull request; a review summary cannot take a reaction. The
  reaction only shows the comment was read and changes nothing Wonka does.
- **Refusals.** Wonka posts no reply when it carries out a command; when it
  refuses one, it replies saying why.
- **When.** Commands are handled at the next `work` call or webhook delivery;
  a running apply also checks for cancellation.
- **Where.** A `/wonka` line in a comment on a file or in a review summary is
  not acted on; Wonka replies once in the conversation that commands go there.
- **Edits.** Wonka reads a command as it stands when it handles it. An edit
  to a command Wonka already carried out or refused is ignored: Wonka replies
  once that a new comment is needed, and stays silent on later edits.
- **After `/wonka plan` on a pull request.** Until the new plan opens its
  own pull request, which closes the earlier one, Wonka keeps reading
  commands on the earlier pull request while it is open, and posts there
  the notices that ask a person to act, such as work that failed.
- **Order.** A `/wonka cancel` refuses the `/wonka plan`, `/wonka apply`, and
  `/wonka allow` comments written before it that Wonka has not acted on yet.

### 7.6 Cancelling

Cancellation lets the current round finish, then stops before another round,
commit, or push, even when that round passes.

- Implementation changes stay in the clone.
- An interrupted conflict resolution is aborted.
- An unfinished refactor is discarded when the next run starts.
- `wonka apply` run by hand notices a cancel too, while the hold applies only
  to `work` and `serve`.

### 7.7 Which repositories

`wonka work` takes, in this order of preference:

1. the repository you give it: `wonka work <owner>/<repository>`;
2. the repositories `[github]` `repositories` lists, in that order;
3. every repository of `[github]` `org` that your account can see, found with
   one issue search and taken by name.

With none of them, it exits 1 and names both settings.

### 7.8 Limit open pull requests

`work` keeps at most `[github]` `max_open_pull_requests` of Wonka's pull
requests open in each repository it changes, draft or ready.

- At the limit, an issue without an open pull request is neither planned nor
  implemented, and `work` prints `Waiting:` for it.
- Issues whose pull request is open still get their comments, CI failures, and
  conflicts handled, since finishing them is what frees a place.
- `apply` ignores the limit.

### 7.9 Code in other repositories

Issues can live in one repository, such as a team tracker, and change
others. List the repositories they may change in `[github]`
`code_repositories`:

```toml
[github]
repositories = ["acme/tracker"]                       # where the issues are
code_repositories = ["acme/widgets", "acme/gadgets"]  # what they change
```

#### 7.9.1 Which repository an issue changes

The repositories an issue may change are chosen the first time Wonka takes it:

1. the ones its labels `wonka:<owner>/<repository>` name, such as
   `wonka:acme/widgets` (the prefix is `[github]` `label`);
2. without such a label, every repository listed.

An issue whose label names a repository the list leaves out is not started:
`work` prints why and tries again at its next run. Create the labels on the
repositories the issues are in, such as
`gh label create wonka:acme/widgets --repo acme/tracker`.

With one candidate, the issue changes it. With several, the planning agent reads
a clone of each and decides:

- A plan for one pull request names its repository under `## Repository`, and
  the issue changes that one.
- An issue that needs changes in several ends in a `## Split`, with one piece
  per pull request and repository, which Wonka files as sub-issues in the
  issue's repository.

Once a run has started, the repository stays, even if the labels change.

#### 7.9.2 What happens where

- **On the issue:** the plan, the status comment, notices, and `/wonka`
  commands, as for any issue.
- **In the repository changed:** the clone, the branch
  `wonka/<owner>/<repository>/<number>-…` named after the issue's repository,
  the pull request, its CI checks, and the lessons.
- The pull request names the issue as `acme/tracker#42`, in its title and in
  its `Closes` line.
- Wonka's GitHub login or App needs access to both repositories, and `wonka
  serve` needs the webhook on both. Run `wonka doctor <owner>/<repository>`
  for each.

#### 7.9.3 Branches of a split

- Each sub-issue's branch is named after the parent,
  `wonka/<parent owner>/<parent repository>/<parent number>-<slug>`, with the
  parent's title as the slug, so the branches of one split share a name in
  every repository.
- Pieces that go to the same repository carry their number in the `## Split`'s
  order: `42-1-<slug>`, `42-2-<slug>`, … A repository with one piece gets no
  number.
- A sub-issue's pull request says `Closes <sub-issue>` and `Part of <parent>`,
  never closing the parent, and lists the pull requests the other pieces
  already have.

## 8. Approving packages

When a plan lists packages under `## Dependencies`, Wonka installs them only
once the exact result is approved.

### 8.1 How an approval works

1. Wonka has uv, npm, Go, or cargo work out what the plan asks for and checks every
   package that is new or changed, including the ones other packages need. The
   `[dependencies]` settings say how strictly.
2. When every package passes every check, Wonka approves the list itself and
   goes on in the same run. With `new_packages = "ask"` it waits for a person
   even then.
3. Otherwise the whole list waits and the issue gets `wk-stuck`. Its status
   comment lists each package with its version, source, and hash, its release
   date, whether the issue or only the plan named it, whether it runs code of
   its own when installed or built, its known reports, and each check it
   failed, with what accepting that failure means.
4. You answer with the command the status comment shows:
   - `/wonka allow` approves exactly that list, when no check fails.
   - `/wonka allow <name>...` also accepts the failures it names, for those
     exact packages in this issue only. When another check still fails, what
     you accepted is kept but nothing is approved.
   - `/wonka plan <guidance>` changes the list.
5. Wonka writes the approved files, installs them, and carries out the plan.
   The pull request lists each package, whether a person or Wonka approved it
   and when, and each failure that was accepted and by whom.

### 8.2 Failed checks you can accept

You can accept any failed check, but only by its name. No setting and no
`/wonka allow` without names does it for you:

| Name | The package | What accepting it means |
| --- | --- | --- |
| A report's ID, such as `MAL-2026-1` | Is reported as malware | It is reported as malicious, and its code will run in the sandbox and reach the pull request |
| A report's ID, such as `GHSA-…` | Has a vulnerability that `refuse_severity` refuses | The vulnerability comes with the package |
| `no_hash` | Has no verified hash in the lock file, or is a build requirement, which no lock file pins | Wonka cannot tell whether the file it installs later is the one that was checked |
| `other_source` | Is not known to come from the public registry | Wonka cannot vouch for where it comes from |
| `unknown_code` | Is not known to run no code of its own | Installing or building it may run its code, with a network |
| `needs_build` | Is a Python package that must be built to learn what it needs | Its build code runs in the sandbox, with a network, while Wonka is still working out the list |
| `no_wheel` | Is a Python package without a wheel that fits the sandbox | Its build code runs with a network, and may fetch packages no lock file pins and no check covers |
| `withdrawn` | Is a release its publisher took back, which PyPI and crates.io call yanked, npm unpublished, and Go retracted | The publisher advises against this version, often because it is broken |
| `bad_date` | Has no release date, or one in the future | Wonka cannot tell how old the version is |
| `too_new` | Was released less than `min_age_days` ago | A problem in it may not be known yet |
| `no_osv` | Could not be looked up in OSV | Known vulnerabilities and malware may have been missed; once OSV answers, its reports count |

### 8.3 What an approval covers

- **The list as you saw it.** Only the list as the status comment showed it
  when you wrote the command. After a change to the list, Wonka asks again and
  refuses a command written before. A list too long for one comment cannot be
  approved by a person.
- **Later installs.** Before each one Wonka asks OSV again. A new report that
  refuses a package takes the approval back, and the issue waits until you
  accept the report or change the plan. When OSV cannot be reached, the next
  run tries again, or you accept `no_osv`.
- **Package manager settings,** such as another package index, are no exact
  package, so nothing can approve a change to them: the issue stops with an
  error naming the file. Change them on the base branch yourself.
- **`--yolo`** skips none of this.

### 8.4 Python packages

For Python, Wonka runs uv on the base branch's `pyproject.toml` and `uv.lock`:

- **Versions.** Locked packages keep theirs unless a new package needs another,
  and the list shows every change. uv prefers versions older than
  `min_age_days`, and takes a newer one, which then fails `too_new`, only when
  no older one fits. A project with its own `exclude-newer` keeps that instead.
- **Where they go.** Into the project of the folder the plan names: under
  `[project]` `dependencies`, or in the `dev` dependency group for development
  use. A workspace member that is no folder of its own for Wonka cannot get
  one.
- **Ranges** are Python's, such as `>=1.2,<2`. A plan with `^1.2` or `~1.2` is
  rejected.
- **A package without any wheel,** when it is new, waits with `needs_build`:
  only building it tells which other packages it needs, so the list may lack
  some. Accept it together with the other checks it fails, and the next run
  builds exactly that version, from the file whose hash the list showed. Wonka
  then checks the complete list, and waits again if anything else fails. One
  the base branch already locks is not built for the list.
- **What still stops the issue** with an error, as a build that cannot be
  accepted would be needed: a `pyproject.toml` that computes its dependencies
  or optional dependencies (`dynamic`; a computed version is fine), a package
  from git or a URL that has no wheel, and a package whose build itself needs
  one without a wheel. Add the packages on the base branch yourself, or
  comment `/wonka plan <guidance>`.
- **When PyPI does not answer,** its packages fail `no_hash` and `bad_date`,
  and the next run asks again.

### 8.5 Node packages

For Node, Wonka runs npm on the base branch's `package.json`,
`package-lock.json`, and `.npmrc`:

- **Versions.** Locked packages keep theirs unless a new package needs another,
  but one the plan names moves to the newest version its range allows. npm
  prefers versions older than `min_age_days`, and takes a newer one, which then
  fails `too_new`, only when no older one fits. A project whose `.npmrc` sets
  `before` or `min-release-age` keeps that instead.
- **Where they go.** Into the `package.json` of the folder the plan names, which
  for a workspace is its root. A package that is in `dependencies` already
  stays there, also when the plan asks for it for development.
- **Ranges** are npm's, such as `^1.2`, `~1.2.3`, `>=1.2 <2`, or `1.x`. A tag such
  as `latest`, an alias, or an address is rejected.
- **Install scripts** do not run while Wonka works out the list, which says for
  each package whether it has one. They run at the install, with a network. The
  list says "no" only when both the lock file and the registry do; when they
  leave it open, as a lock file of version 1 always does, the package fails
  `unknown_code`.
- **Bundled packages,** which come inside the archive of another, fail `no_hash`,
  `other_source`, `unknown_code`, and `bad_date`, as no registry vouches for
  them. Tailwind CSS 4 brings some.
- **What stops the issue** with an error: an `npm-shrinkwrap.json`, peer
  dependencies that conflict, and a package made for another platform than
  Linux alone. The error gives npm's code but not its message, as that may
  quote `.npmrc`. A private registry that needs a token cannot answer, as the
  sandbox gets none.
- **Deprecated versions** pass, as npm marks many that are only old.
- **When the npm registry does not answer,** its packages fail as with PyPI.

### 8.6 Go modules

For Go, Wonka runs `go get` and `go mod download all` on the base branch's
`go.mod` and `go.sum`:

- **Versions.** A plan names one exact version, such as `v1.2.3`, or none. For
  none, Wonka takes the newest release that is older than `min_age_days`, or the
  newest of all when none is. Go then picks the lowest versions that all modules
  accept of what those need.
- **What is added.** Every module that any package of the requested one needs,
  so that the tests run offline whichever an agent imports. `go mod tidy` would
  remove the ones your code does not use. A module the plan asks for is not
  marked `// indirect`. Go has no packages for development only.
- **Where modules come from.** Only `proxy.golang.org`, and each must be in the
  checksum database `sum.golang.org`. Any other, such as one in a private
  repository, stops the issue with Go's message, which names it. One that a
  `replace` line swaps fails `other_source`, `no_hash`, and `bad_date`.
- **Release dates.** A commit's date is the publisher's word. So a version that
  entered the checksum database within the last `min_age_days` counts as released
  then, to the day, whatever its commit says. For an older one the list shows
  the date of the commit.
- **Code.** Downloading and building a module runs no code of it, so the list
  says "no" for each. It does not say which ones have C code for cgo to compile.
- **Modules without a `go.mod`,** whose version ends in `+incompatible`, do not say
  what they need. The plan must name those modules too, or the tests that import
  the module fail offline.
- **What stops the issue** with an error: a module that needs a later Go than
  `go.mod` asks for, as Wonka changes neither its `go` nor its `toolchain` line; a
  `go` line below 1.17; a `go.work` workspace; and a `vendor` folder.
- **When one of Go's services does not answer,** its modules fail as with PyPI.

### 8.7 Rust crates

For Rust, Wonka runs `cargo add` and `cargo update` on the base branch's
`Cargo.toml` and `Cargo.lock`, which needs Rust 1.68 or later:

- **Versions.** Locked crates keep theirs unless a new one needs another, and
  the list shows every change. When the plan names no version, Wonka takes the
  newest stable one that is older than `min_age_days` and fits the project's
  `rust-version`, or the one `Cargo.lock` has already.
- **Age.** Before Rust 1.100, cargo cannot prefer older versions. Wonka then
  moves only the crates the plan asks for to an older version that fits, and one
  that they need may fail `too_new`. Accept it, or wait until it is old enough.
- **Where they go.** Into the package of the folder the plan names: under
  `[dependencies]`, or `[dev-dependencies]` for development use. A crate that is
  in `[dependencies]` already stays there, and one that only
  `[workspace.dependencies]` has is taken from it.
- **Ranges** are cargo's: `1.2`, which means `^1.2`, `~1.2`, `=1.2.3`, `1.*`, or
  `>=1.2, <2`. A plan cannot ask for features, so a crate comes with its
  default ones.
- **Code.** The list says "yes" for a crate with a build script or a procedural
  macro, which run when the crate is compiled. Nothing is compiled to learn it:
  Wonka reads the crate's archive.
- **What stops the issue** with an error, which gives only the known parts of
  cargo's message, as the rest may quote a login:
  - a `Cargo.toml` that holds only a workspace, or whose workspace is in a
    folder above;
  - a workspace member pattern with `**`;
  - a crate that is there already from git, a path, another registry, or the
    workspace;
  - a private registry or git repository that needs a login;
  - a cargo configuration with `paths`, `patch`, `source`, `include`, or
    `resolver.lockfile-path`, such as that of vendored crates or a mirror.
- **Other cargo settings,** such as a proxy, are not used while Wonka works out
  the list.
- **When crates.io does not answer** for the crates a plan names, the issue stops
  with an error. When it does not for the others, they fail as with PyPI.

## 9. Host Wonka

### 9.1 On a server

The repository's `deploy/` folder holds three systemd units:

| Unit | Does |
| --- | --- |
| `wonka-serve.service` | Runs `wonka serve` and restarts it when it fails |
| `wonka-work.timer` | Starts `wonka-work.service`, one `wonka work` pass, every 10 minutes |

- systemd never starts a pass while the last one runs, so the timer needs no
  `flock`.
- No unit runs `wonka clean`: a `work` pass cleans up once a day, as
  [Clean up](#124-clean-up) says.
- They are user units, not system ones, because the sandbox is rootless Podman
  run as the user Wonka works as.
- They run `~/.local/bin/wonka` from that user's home folder and set no paths,
  so Wonka reads `~/.wonka/config.toml`, `~/.wonka/.env`, and
  `~/.wonka/workspace`, as it does by default.

#### 9.1.1 Install the units

On a Debian or Ubuntu host:

1. Create a dedicated user and install git, the GitHub CLI, and the
   sandbox's packages (see [Safety](#14-safety)):

   ```bash
   sudo adduser --disabled-password --gecos "" wonka
   sudo apt-get install git gh podman passt
   sudo loginctl enable-linger wonka
   ```

   Lingering starts the user's systemd instance at boot and keeps it running
   without a login session.
2. Open a shell as that user, point it at the user's systemd instance, which
   `sudo` does not do by itself, and run the installer. It finds the packages
   from step 1, which that user cannot install without `sudo`, installs uv
   and Wonka, and runs `wonka setup`, whose last part installs the units and
   starts them:

   ```bash
   sudo -iu wonka
   export XDG_RUNTIME_DIR=/run/user/$(id -u)
   curl -fsSL https://raw.githubusercontent.com/moises-querol/wonka/main/install.sh | bash
   ```

   Add `WONKA_WEBHOOK_SECRET` to `~/.wonka/.env` for `serve`, as
   [Act on webhooks](#95-act-on-webhooks) says. The timer runs `wonka work`
   without a repository, so set `[github]` `repositories` or `org`, as
   [Which repositories](#77-which-repositories) says. After either change, run
   `wonka setup` again to choose `serve` or the timer.
3. Check that they run:

   ```bash
   systemctl --user status wonka-serve.service wonka-work.timer
   curl -i http://127.0.0.1:8080/healthz
   ```

   `serve` answers `GET /healthz` on `[serve]` `address` with `200` and no
   body while it can route deliveries and take actions, and `503` otherwise,
   including while it shuts down,
   so a proxy or a monitor can also tell when to restart it. It needs no
   signature.

#### 9.1.2 Read the logs

| To see | Run |
| --- | --- |
| The log of `serve` | `journalctl --user -u wonka-serve` |
| The log of `work` | `journalctl --user -u wonka-work` |
| The daily clean-up | `journalctl --user -u wonka-work`, in the lines marked `clean-up` |
| When the next pass runs | `systemctl --user list-timers` |

[Read the log of a pass](#94-read-the-log-of-a-pass) explains the lines.

#### 9.1.3 Upgrade on a server

Run the installer again as that user, which upgrades Wonka to the latest
release, then `systemctl --user restart wonka-serve`; the next pass of `work`
runs the new version by itself. Upgrading is safe while Wonka runs, as
[Upgrades and downgrades](#123-upgrades-and-downgrades) describes, but restart
`serve` right after anyway, so it runs the new version at once.

When `wonka doctor` warns that a unit is not as the new version ships it,
`wonka setup` replaces it. Keep changes of your own in
`systemctl --user edit <unit>`, which setup never touches.

### 9.2 In a container

Each release is also published as the image `ghcr.io/moises-querol/wonka`,
tagged with its version and `latest`, an alternative to the installer. It holds
that release of Wonka, with git, `gh`, uv, and the Podman client, and runs
`wonka` as a non-root user. The host needs rootless Podman and `passt`; the
image does not run under Docker.

#### 9.2.1 How the container reaches the host

The container runs no repository code itself: it starts each sandbox next to
itself through the host user's rootless Podman socket.

- The sandbox mounts each clone at its path on the host, so the container mounts
  the host's `~/.wonka` at that same path and sets `HOME` to match. Wonka reads
  its config file, `.env`, and workspace there as it would on the host.
- `--userns=keep-id` runs it as the host user, so the files it writes stay that
  user's.
- Nothing else of the host's home is mounted, so a `gh auth login` made in the
  container is lost when it exits: keep `GH_TOKEN` in `~/.wonka/.env`, or a
  GitHub App's key file under `~/.wonka`.

**The socket gives the container control of every container of that user.**
Mount it only for the user Wonka works as, such as the dedicated one of
[On a server](#91-on-a-server), never for a person's own account.

#### 9.2.2 Keep the database

**The database survives only through the `~/.wonka` mount.** Every command
below has `-v "$HOME/.wonka:$HOME/.wonka"` and `-e HOME="$HOME"`; keep both.

- The database, `~/.wonka/workspace/wonka.db`, is then a file on the host, as
  are the settings, keys, and clones. Removing the container, `--rm`, and
  upgrading the image leave them alone.
- Without the mount, Wonka writes inside the container, and all of it is
  deleted with the container.
- The image declares no volume of its own: each new container would start with
  an empty one, and `--rm` deletes it. A named volume does not work either,
  since the sandboxes need each clone at the same path on the host.
- `setup`, `serve`, `work`, and a Wonka installed on the same host share that
  one database safely. Keep them on the same version.
- To move to another host, stop every Wonka command and copy `~/.wonka`.
- A `[paths]` `workspace` or `database` outside `~/.wonka` needs a mount of its
  own, at the same path, in every command below. For a database in
  `/srv/wonka`, add `-v /srv/wonka:/srv/wonka`. `doctor` fails in a container
  when either path is not on a mount from the host, and names it.

#### 9.2.3 Run the container

1. As that user, start the Podman socket, and put the GitHub token where the
   container reads it:

   ```bash
   systemctl --user enable --now podman.socket
   mkdir -p ~/.wonka
   echo "GH_TOKEN=<token>" >> ~/.wonka/.env
   chmod 600 ~/.wonka/.env
   ```

2. Set Wonka up and check it from the container:

   ```bash
   podman run --rm -it --userns=keep-id \
     -v "$HOME/.wonka:$HOME/.wonka" -e HOME="$HOME" \
     -v "$XDG_RUNTIME_DIR/podman/podman.sock:/run/podman/podman.sock" \
     -e CONTAINER_HOST=unix:///run/podman/podman.sock \
     ghcr.io/moises-querol/wonka:latest setup
   ```

   Run the same command with `doctor` in place of `setup` to check it again.
3. Run `serve` in the background. `--network=host` lets it listen on
   `[serve]` `address` on the host, `127.0.0.1:8080` by default:

   ```bash
   podman run -d --name wonka-serve --userns=keep-id --network=host \
     -v "$HOME/.wonka:$HOME/.wonka" -e HOME="$HOME" \
     -v "$XDG_RUNTIME_DIR/podman/podman.sock:/run/podman/podman.sock" \
     -e CONTAINER_HOST=unix:///run/podman/podman.sock \
     ghcr.io/moises-querol/wonka:latest serve
   ```

4. Run one pass of `work`, by hand or from a timer or cron in place of
   `~/.local/bin/wonka work`:

   ```bash
   podman run --rm --userns=keep-id \
     -v "$HOME/.wonka:$HOME/.wonka" -e HOME="$HOME" \
     -v "$XDG_RUNTIME_DIR/podman/podman.sock:/run/podman/podman.sock" \
     -e CONTAINER_HOST=unix:///run/podman/podman.sock \
     ghcr.io/moises-querol/wonka:latest work
   ```

On a host with SELinux, add `--security-opt label=disable` to each command so
the container may use the socket and the mounted folder.

Read the logs of `serve` with `podman logs wonka-serve`.

#### 9.2.4 Upgrade a container

Run `podman pull ghcr.io/moises-querol/wonka:latest`, then
`podman rm -f wonka-serve` and start it again; the next `work` runs the new
image by itself. Upgrading is safe while Wonka runs, as
[Upgrades and downgrades](#123-upgrades-and-downgrades) describes.

### 9.3 Run from cron

On a host without systemd, run `work` from cron instead. Wrap it in `flock`
so calls do not overlap. Cron starts in your home folder, where no project
`.env` is found, so keep the keys in `~/.wonka/.env`, which is read from any
folder. With `[github]` `repositories` set, one line covers them all:

```cron
*/10 * * * * flock -n /tmp/wonka-work.lock /home/ubuntu/.local/bin/wonka work >> /home/ubuntu/wonka-work.log 2>&1
```

A pass also cleans up once a day, as [Clean up](#124-clean-up) says, so the
clones of finished issues do not fill the disk.

A reboot or a killed call leaves sandbox containers behind; `wonka` clears
them by itself (see [Safety](#14-safety)).

`flock` lets one pass run at a time, so an issue labelled while a pass runs
waits for the slowest issue of that pass before the next pass takes it, even
with `--workers` above 1.

### 9.4 Read the log of a pass

A pass whose output is not a terminal logs what changed, and nothing when
nothing did:

```text
2026-12-19T18:05:01+01:00 INFO acme/widgets#90 Every check passed; marked the pull request ready for review.
2026-12-19T18:05:01+01:00 INFO acme/widgets#90 Waiting for review: https://github.com/acme/widgets/pull/222
```

- `wonka work`, `wonka clean`, and `wonka serve` stamp their own lines with date
  and time, so the crontab needs no `date` before either command.
- The level (`INFO`, `WARNING`, or `ERROR`) and the issue or repository
  follow; a message about neither names none. The other lines of a message
  with several are indented under its first.
- A line of the daily clean-up says `clean-up` between its level and the
  issue or repository; `wonka clean` run by hand leaves it out.
- An `INFO` or `WARNING` message over 200 characters is cut between words and
  put on one line; a link at its end is kept. An `ERROR` is never cut, and
  `--debug` shows every message whole.
- What an issue waits for is logged once, until it changes; `--debug` adds how
  many messages a pass left out.
- `WARNING` is a problem Wonka carries on from, such as a status comment it
  could not edit. It is logged once, like any other message, until it changes.
- `ERROR` is a failure someone may have to act on. It is logged on every pass,
  on stderr; everything else goes to stdout.
- An issue only a person can do gets one line with the start of what to do and
  the issue's link; its status comment lists it all.
- A repository at its daily token budget gets one line, not one per issue.
- `wonka status` shows every issue's state, and when the last pass finished,
  which tells a quiet log from a cron that stopped.

### 9.5 Act on webhooks

`wonka serve` receives GitHub's webhook deliveries and takes the next action
on each issue they concern, the same one `work` takes. A new label, a review
comment, a `/wonka` command, a finished CI run, or a push that makes a branch
conflict is then acted on at once instead of at the next cron tick.

#### 9.5.1 Set up the webhook

1. Put it behind a reverse proxy or a tunnel that GitHub can reach at a
   fixed HTTPS address, such as Caddy or nginx on a hostname you own, or a
   named Cloudflare Tunnel. A tunnel whose URL changes when it restarts would
   need the webhook updated each time. `serve` listens on `[serve]` `address`
   (`127.0.0.1:8080`) for `POST /webhook` and serves no TLS. The proxy must
   pass on `Content-Length`: a delivery without it is answered 413.
2. Set `WONKA_WEBHOOK_SECRET` in the environment or `.env` to the webhook's
   secret. `serve` will not start without it, and rejects a delivery whose
   signature does not match.
3. In the GitHub App's webhook settings, or a repository's **Settings →
   Webhooks**, set the URL to `https://<your host>/webhook`, the content type
   to `application/json`, the secret, and the events below.

#### 9.5.2 Events Wonka acts on

| Event | Issue whose next action is taken |
| --- | --- |
| Issues (`labeled` with `[github]` `label`) | That issue |
| Issue comments, on a labelled issue or a sub-issue Wonka filed | That issue |
| Issues (`closed`), on a sub-issue Wonka filed | Its parent, and the sub-issues blocked by it |
| Sub-issues (`sub_issue_added`), for a sub-issue Wonka filed | That sub-issue |
| Issue comments, pull request reviews, and pull request review comments, on a pull request from a branch under `[github]` `branch_prefix` | The issue the branch belongs to |
| Check suites (`completed`), for the head commit of such a pull request | The issue the branch belongs to |
| Statuses (`success`, `failure`, `error`), for such a pull request's branch | The issue the branch belongs to |
| Pull requests (`closed`), from a branch under `[github]` `branch_prefix` | The issue the branch belongs to, alone: its step records the merge or close and the issue's history |
| Pull requests (`synchronize`), a person's push to a branch under `[github]` `branch_prefix` | The issue the branch belongs to, alone: its step checks work that stopped unfinished again |
| Check runs, other pull request actions, and the other check suites and statuses of such a pull request | No action: they only record its checks, review, and mergeability |
| Pushes to the base branch | Every labelled issue with an open pull request, so conflicts are found |
| Check suites (`completed`), for the base branch | No issue: Wonka reads the branch's own latest commit |
| Statuses (`success`, `failure`, `error`), for the base branch | No issue: Wonka reads the branch's own latest commit |

Every other delivery does nothing.

#### 9.5.3 How a delivery is taken

- A delivery is answered at once, before Wonka asks GitHub anything, and is
  routed to its issues afterwards in the order they came. GitHub's delivery
  log therefore shows a delivery as accepted even when routing it fails
  later; that failure is only in `serve`'s log.
- Before answering, `serve` stores the delivery in the workspace's
  `serve_deliveries/` folder, and keeps it there until the actions it called
  for finish. When `serve` starts, it routes the stored deliveries again, in
  the order they came and before any new one, so a restart or a crash loses
  none, and an action a crash cut short starts again.
- A delivery GitHub sends again, with an `X-GitHub-Delivery` id `serve`
  already stored or finished, starts nothing.
- When GitHub fails to answer while a delivery is routed, `serve` tries again
  after 2, 4, 8, and 16 seconds, then drops the delivery with a line naming
  its id. A delivery that lacks what routing reads is dropped at once.

#### 9.5.4 How actions are queued

- Up to `[serve]` `workers` issues (2) are acted on at once, never one issue
  twice at once.
- Deliveries for an issue that is already waiting are merged, so a burst of
  comments starts one action.
- A `/wonka cancel` takes the issue's waiting action off the queue.
- An action on a sub-issue Wonka filed, other than for a comment, is followed
  by one on its parent, so the parent's status comment keeps up.
- A completed check suite or a final commit status on the base branch concerns
  no issue of yours, so it skips the queue: Wonka reads the branch's own latest
  commit and reports what it finds in the `wk-base-broken` marker issue.
- While the model account is out of credit, as described for `work`, an
  action is skipped rather than kept, so the next pass of `work` or the next
  delivery takes it once the account has credit.

#### 9.5.5 What a delivery records

Before it is routed, a delivery about a pull request of an issue in the database
records that pull request's state:

- **Checks:** passing, failing, or pending, from check runs, check suites, and
  statuses. A passing check never clears a failing one; only a check that starts
  again, or a new push to the branch, does.
- **Review:** approved or changes requested from a submitted review; no review
  once it is dismissed. A comment-only review changes nothing.
- **Mergeability:** clean or conflict from a pull request delivery, and unknown
  after a push until GitHub works it out.

Each part keeps when it last changed. Only these values are kept, never the
delivery's text.

#### 9.5.6 The log of `serve`

`serve` logs one line per delivery, and an action that fails is logged as an
error without stopping the server. Its log has the format of `work`'s, on stdout
but for the errors:

```text
2026-12-19T18:05:01+01:00 INFO Listening on http://127.0.0.1:8080/webhook
2026-12-19T18:07:12+01:00 INFO acme/widgets issue_comment: acme/widgets#90 queued
2026-12-19T18:07:13+01:00 INFO acme/widgets#90 Started run 2 because of comments on the pull request
```

#### 9.5.7 Stop `serve`

On `SIGTERM` or `SIGINT`, such as `systemctl --user stop wonka-serve`:

- It answers new deliveries and `GET /healthz` with `503`, and starts no new
  action.
- It gives the running ones `[serve]` `shutdown_seconds` (60) to finish before
  it exits. Keep the limit below systemd's `TimeoutStopSec` (90 seconds by
  default), after which systemd kills the service.
- Deliveries not finished stay stored for the next start.

#### 9.5.8 Keep `work` running too

`work` keeps working unchanged, so keep its timer or cron entry, which may then
run less often, to catch what arrived while `serve` was down. Both take the
issue's lock, so they never work on the same issue at once, even when either
takes several issues at a time.

## 10. Lessons

Wonka learns from what went wrong on a repository so later issues avoid it.
Each lesson is a line starting `- Always` or `- Never`, kept in Wonka's
database for the repository the issue changed, in one of two kinds:

| Kind | Learned from |
| --- | --- |
| `implement` | Rounds whose tests or review failed, and failed CI checks. Learned once the work publishes, or, for work that stopped unfinished, once Wonka records its pull request merged; a pull request closed without merging teaches nothing |
| `review` | Pull request comments that asked for a change |

### 10.1 How lessons are added and used

- At most three are added per run, each ending with its issue, such as
  `(#42)`, or `(acme/tracker#42)` for an issue of another repository.
- Wonka prints how many it added and of which kind; `--debug` prints each one.
- Every agent follows them, and the review checks the review lessons as one
  more criterion.

`wonka status --lessons <owner>/<repository>` prints a repository's lessons
of each kind. They cannot be edited for now. Wonka keeps at most 40 of each kind.

### 10.2 How lessons are compiled

When a kind has no room for three more, Wonka compiles its older lessons before
learning:

- One model call rewrites them as at most half as many, each ending
  `(compiled)`, merging the ones that say the same thing.
- The newest 20 lessons Wonka learned, and any lesson without `(#…)` or
  `(compiled)`, stay as they are.
- The lessons it replaced are archived in the database, which no agent reads.
  How long they stay, and how to turn lessons off, is in
  [Data Wonka keeps](#13-data-wonka-keeps).
- A compilation that is not all valid lessons, or has too many, changes
  nothing.

## 11. Track the work

### 11.1 Watch a run

`plan`, `apply`, and `work` print what they are working on:

```text
10:02:14 Started round 1 because of the plan
10:02:14 Started implementing the changes
10:02:14 Started the implementation agent with a limit of 20 steps
10:03:02 Started running the tests
10:03:02 Started reviewing the changes
```

The `limit of 20 steps` applies to round 1's implementation agent, not to the
whole run.

Add `--debug` for the full log: every `git`, `gh`, and `podman` command, tool call, test
result, review verdict, and commit.

#### 11.1.1 The issue's log

Follow a run in the issue's log as it is written. `wonka status <issue>`
prints it as JSON, with no `version`: the database's schema revision says
which shape it has. A field with no value is left out:

```bash
wonka status acme/widgets#42 | jq '{status, updated_at}'
```

- `status` is the current phase, such as `implementing`, `testing`, or
  `reviewing`.
- `updated_at` is when the issue last made progress: a run, a change of
  status, or its pull request marked ready. A call that finds nothing to do
  leaves it as it was.
- `runs` holds every round, test result, review verdict, and lesson.
- `tool_calls`, on each agent's entry, lists what the agent asked for. `turn` is
  the turn that asked, numbered from 1 each time the agent starts, so a review
  that runs again repeats numbers. `error: true` means the tool refused or
  failed. A command that exits non-zero is not an error here: its exit code is
  in `code_steps`.
- `last_step` is where the last call got to. It ends on the issue's status, such
  as `pr_open`, or with an `error` on the phase the call stopped in, including
  those before a run starts, such as `clone`, `install`, and `baseline`. No
  `finished_at` means it is still running or the process died in it.
- `code_steps` holds every process that ran the repository's code, on this
  machine or in the sandbox: the dependency install, the tests, and the agents'
  commands, with the exit code, whether it timed out, and any failure's output.
  The database keeps them in a table of their own, which
  `wonka status <issue>` adds to the log it prints.

### 11.2 Token usage

#### 11.2.1 Tokens in the log

The log records the tokens of every model request, by model, as the
provider reported them:

- `usage` in each `planning` entry, for a plan call;
- in each run, the `usage` of every round, review, refactor, and rebase
  attempt, plus `model_calls` for single calls such as commit messages.

`input_tokens` includes the tokens read from and written to the provider's
prompt cache (`input_token_details.cache_read` and `cache_creation`), and
`output_tokens` includes reasoning tokens. Add them up with:

```bash
wonka status <owner>/<repository>#<number> \
  | jq '[.. | objects | select(has("input_tokens"))]
    | {input_tokens: (map(.input_tokens) | add), output_tokens: (map(.output_tokens) | add)}'
```

#### 11.2.2 Each model request

Each agent also records `requests`, one entry per model request, in order:

```json
"requests": [
  {"input": 12000, "output": 800, "cache_write": 11000, "seconds": 9.4},
  {"failed": "ModelTimeoutError", "seconds": 300.0}
],
"retries": 2
```

- `input`, `output`, `cache_read`, and `cache_write` are the request's tokens;
  a kind it had none of is left out. As in `usage`, `input` includes the
  tokens read from and written to the cache.
- `failed` names the error that ended a request. Providers report most usage
  at the end of an answer, so a failed request's tokens are not known, and
  `usage` may count fewer tokens than you paid for.
- `retries` counts the requests tried again because the provider failed, and
  is left out at zero. A retried request is one entry.
- A round cut short by its limits writes its report with one more call, which
  counts in the round's `usage` but has no entry.

#### 11.2.3 Tokens by issue

`wonka status` shows the totals for each issue, split by how providers bill
them:

- `INPUT`: input tokens not read from or written to the cache;
- `CACHE READ` and `CACHE WRITE`: input tokens read from and written to it;
- `OUTPUT`: output tokens.

Its last line says when the last `wonka work` pass finished. A pass also counts
when it found no issue, was paused, or had an issue fail; one that an error
stopped, such as a rejected API key, does not, and neither do the steps of
`serve`.

`status` reads only the database, so it works offline. It knows a pull request
was merged or closed once Wonka has recorded it: at once with `serve`'s webhook,
else on the next `work` pass or `clean`. Until then it lists the issue with its
last status, such as `pr_open`.

#### 11.2.4 Status as JSON

`wonka status --json` prints the same as a JSON object, for scripts that
compare issues or models: `last_pass`, the UTC time of that pass or null
before the first, and `issues`; `--all` adds finished ones as for the table.
Each issue holds:

- `issue` (`<owner>/<repository>#<number>`), `status`, `pull_request` (its
  URL or null), and `updated_at`;
- `tokens`: the exact `input`, `cache_read`, `cache_write`, and `output`
  counts behind the table's columns;
- `seconds`: the time the plan calls and runs that finished took; a run still
  going adds nothing yet;
- `runs`, `rounds` (in every run), and `steps` (the model requests of every
  agent);
- `criteria`: `met` and `total` of the latest review, or null before one;
- `profiles`: the settings profiles the issue's calls ran with.

An issue whose log is missing or unreadable has only `issue` and an `error`
saying why.

```bash
wonka status --all --json | jq '.issues[] | {issue, status, seconds, tokens}'
```

`wonka clean` keeps the logs for `[retention]` `record_days`, so both work
after merging.

#### 11.2.5 Tokens by day, model, or role

`wonka usage` shows what the model calls for each repository used today, in
UTC: their requests and tokens by kind, and how much of the daily limit is
left.

```bash
wonka usage --by model --days 7
```

- `--by` adds the usage up by `day` (the default), `hour`, `model`, `role`, or
  `issue`.
- `--days <n>` shows the last `n` UTC days, today included.
- `INPUT` leaves out the tokens read from and written to the provider's cache,
  and `CACHE HIT` is the share of all input read from it. `OUTPUT` includes
  `THINKING`.
- `--json` prints the exact counts for scripts: `usage`, one object per row,
  with the failed requests and seconds too, and `today`, one per repository,
  with its `tokens`, `limit`, `left`, and `resets_at`.
- A running step's usage is added at its round boundaries, so the totals can
  lag behind it.
- The usage is kept per hour, issue, role, model, and effort after the issue's
  log is deleted. It holds no prices.

A token budget counts every kind of token, `CACHE READ` included, since
providers bill them all. When a daily budget stops
a run, the issue's status comment shows the tokens counted for it.

### 11.3 History of finished issues

`wonka status --history <owner>/<repository>` prints, as JSON, what each of
the repository's finished issues took, for estimating the next ones; the
manage-wonka skill estimates a milestone from it:

```bash
wonka status --history acme/widgets | jq '.issues[] | {number, size, outcome}'
```

- `workers` is the `[serve] workers` setting: how many issues Wonka works on
  at once.
- `issues` holds one object per finished issue, by number, issues whose log
  `clean` deleted included:
  - `number`, and `outcome`: `merged` or `closed`;
  - `size`, the plan's `## Category` size, and `measured_size`, the size its
    pull request [measured](#542-how-a-change-is-measured), each null when
    unknown;
  - `kind`, the toolchains its runs used;
  - `tokens`: the `total`, and `by_model`, by the model label the log names;
  - `seconds`: `working`, Wonka's own time on it, and `elapsed`, from
    Wonka's first start to the merge or close, null when either is unknown;
  - `runs`, `review_rounds`, `pull_request`, and the times `issue_opened_at`,
    `started_at`, `pull_request_opened_at`, and `ended_at`.
- The history is written as the pull request's merge or close is recorded,
  by `serve`, `work`, `apply`, or `clean`.

## 12. Workspace

### 12.1 What the workspace holds

```text
~/.wonka/workspace/
  wonka.db      # every issue's plan and log, and each repository's
                # lessons, test baseline, and daily token count
  wonka.db.v<N>.backup  # the database as it was before an upgrade or a
                        # downgrade changed its schema from revision N
  wonka.db.branch-<branch>  # a branch's copy of wonka.db, in dev mode,
                            # as CONTRIBUTING.md describes
  locks/        # one file per issue a command holds, and the schema's two
  <owner>/<repository>/<number>/
    repo/       # the issue's clone, on its branch
    candidates/ # the clones a plan read when it may change several
```

- Deleting an issue's folder only deletes its clones: the next call clones
  again and goes on from the issue's log.
- `[paths]` `database` puts the database elsewhere, such as on a backed-up
  disk while the clones stay on fast scratch space. Its backups, branch copies,
  `-wal` and `-shm` files, and its schema locks go beside it; the clones and the
  issue holds stay in the workspace.
- When the configured database is missing but `<workspace>/wonka.db` exists,
  every command stops with an error that names both, and starts no empty
  database. Stop Wonka and copy the old file to the new path to move it.

### 12.2 The database

`wonka.db` is SQLite. Its tables, for a look with `sqlite3`:

- `repositories`: each repository, by host, owner, and name.
- `issues`: each issue's log, one column per field, and its plan, its parent
  issue when Wonka filed it for a split, and when it was first saved, last
  saved, and finished. A list or larger field, such as `criteria`, is JSON.
- `runs`: each run of an issue's log.
- `code_steps`: each process that ran an issue's code, with the run it ran
  in, if any.
- `issues.plan`: the plan split at its `## ` headings, as JSON, so
  `sqlite3 wonka.db "SELECT json_extract(value, '$.title') FROM issues,
  json_each(plan, '$.sections') WHERE number = 42"` lists a plan's
  headings.
- `lessons`: each lesson, its kind, its status (`active`, `archived`, or
  `disabled`), and where it came from: the issue it was learned on, a
  compilation, or a person.
- `baselines`: the default-branch tree whose tests last passed.
- `usage`: what model calls used per UTC hour, issue, role, model, and effort.
- `outages`: each model whose provider refused, why, and since when.
- `messages`: a digest of the last message `work` printed on each issue.
- `history`: one row per finished issue and model, which
  `wonka status --history` reads; written as the pull request's merge or
  close is recorded.
- `alembic_version`: the revision of the schema.
- An issue a lesson was learned on keeps an empty row after `clean --purge`,
  so the lesson still names it.
- An existing workspace's files from before the database are not read, so its
  issues start from scratch until a script imports them once, as
  `CONTRIBUTING.md` describes.

### 12.3 Upgrades and downgrades

- A Wonka that changes the database's schema upgrades it on its first command
  and keeps a copy from before, which it checks before it changes anything.
- Upgrading is safe while Wonka runs. The first command of the new Wonka waits
  for the running steps to finish, while no new step starts, then upgrades.
- A command of the older Wonka still running then stops with an error that
  says to upgrade and exits 1. `serve` keeps the deliveries it had not
  finished, and systemd starts it again on the new version; the next pass of
  `work` runs the new version.
- To go back to the older Wonka, downgrade the database with the newer one
  first, as [Go back to an older Wonka](#1232-go-back-to-an-older-wonka) describes.
- When a downgrade fails, or you would rather lose the work done since the
  upgrade, stop every Wonka command, delete `wonka.db-wal` and `wonka.db-shm`
  if they are there, and put the copy back as `wonka.db` instead.

#### 12.3.1 Change the schema by hand

`wonka db` shows and changes the schema revision of the configured database,
or of `PATH/wonka.db` with `--workspace PATH`, and prints its path; in dev mode that is a
branch's copy, when it uses one:

```bash
wonka db current            # the database's revision, and this Wonka's head
wonka db history            # every revision, oldest first, marking the current one
wonka db upgrade [<rev>]    # upgrade now, to the head or to <rev>
wonka db downgrade <rev>    # take it back to an older <rev>, or to base
```

- `upgrade` is rarely needed: every command upgrades the database to its head
  when it first opens it.
- `downgrade` prints the revisions it undoes and asks before it starts, since
  it drops what the older schema cannot hold, such as a new column's data;
  `--yes` skips the question, which a run without a terminal needs.
- Both wait for running steps and copy the database first, as an upgrade
  does, and print the copy's path. A downgrade to `base` drops every table.

#### 12.3.2 Go back to an older Wonka

1. Stop `wonka serve` and the `work` timer.
2. Run `wonka db downgrade <rev>` with the newer Wonka, naming the revision the
   older Wonka's `wonka db current` printed as its head.
3. Install the older Wonka and start them again.

Run in the other order, the downgrade is undone: a newer Wonka upgrades the
database again when it opens it. A newer Wonka still running stops with an error
naming both revisions and exits 1.

### 12.4 Clean up

`wonka clean` looks up the pull request of each issue not yet finished, and
deletes what [Data Wonka keeps](#13-data-wonka-keeps) says is due.

- `wonka work` runs the same clean-up after a pass has taken its issues, when
  none ran in the last 24 hours, by `work` or by `wonka clean`.
- A clean-up that fails in `work` is logged, fails neither the pass nor its
  issues, and runs again a day later.
- Each clean-up, by `work` or by `wonka clean`, counts from when it started,
  whether it then succeeded or failed.
- Run `wonka clean` yourself to clean up now, or with `--purge`.

The clean-up also:

- reads the checks, reviews, and mergeability of each pull request still open
  from GitHub, which replace what `serve` recorded;
- clears the leftover sandbox containers and pulls the toolchain images again,
  as [Safety](#14-safety) describes;
- refreshes the database's query statistics.

It leaves open pull requests, issues without one, folders in use, and GitHub
branches alone.

- Before it deletes the clone of unfinished work whose pull request merged, it
  learns implement lessons from it with the `lessons` role's model; when that
  fails, the clone stays and the next `clean` tries again.
- A pull request it cannot look up, such as one on a repository the GitHub App
  is not installed on, is named and keeps its clone, and the other issues are
  still cleaned.

To delete every finished issue's folder, log, and plan now, with those of the
sub-issues Wonka filed for them, and every database copy:

```bash
wonka clean --purge
```

### 12.5 Debug in the sandbox

`wonka sandbox` opens an issue's clone in the container Wonka runs its code in,
so you can see what a run saw. It needs a clone of the issue:

```bash
wonka sandbox <owner>/<repository>#<number>
```

#### 12.5.1 Run one command

Leave the shell with `exit`. To run one command instead, and exit with its exit
code, put it after `--`. Shell syntax such as `&&` needs its own `bash -c`:

```bash
wonka sandbox <owner>/<repository>#<number> -- make test
wonka sandbox <owner>/<repository>#<number> -- bash -c 'make lint && make test'
```

In a repository with several toolchains, `--folder` opens the container of
one folder's toolchain, working in that folder; the root's is the default:

```bash
wonka sandbox <owner>/<repository>#<number> --folder web -- npm test
```

The container has no network, as for tests. Add `--install` for the network and
uv cache of a dependency install:

```bash
wonka sandbox <owner>/<repository>#<number> --install -- uv sync --frozen
```

#### 12.5.2 What the sandbox keeps and locks

- **It holds the issue.** It refuses to start while Wonka works on the issue. Until
  you leave, a second `wonka sandbox` on it is refused, and `work` and `serve` print
  that the issue is in use and skip it, so a step a webhook asks for meanwhile waits
  for the next `work` run.
- **It stops after an hour,** even in the middle of a session.
- **Your changes are lost when the container exits,** so a command such as
  `rm -rf` cannot harm the clone. Each `-- <command>` is its own container, so
  join commands that build on each other with `bash -c`. Add `--write` to keep
  changes to the clone, for the next run to work on; `--install` keeps them too:

  ```bash
  wonka sandbox <owner>/<repository>#<number> --write -- ruff format .
  ```

- **`.git` is read-only,** so commit from the clone on this machine.

## 13. Data Wonka keeps

Wonka keeps a finished issue's code no longer than it needs it, and its
records for a bounded time. An issue is finished once its pull request was
merged or closed.

### 13.1 What is kept, and for how long

| Data | Where | Deleted |
| --- | --- | --- |
| Clones of target repositories: code, history, commit authors' names and emails | `<workspace>/<owner>/<repository>/<number>/` | When the step that finishes the issue ends, or `clone_days` after it finished |
| Issue logs (URL, title, runs, CI and test failure tails, addressed comment ids) and plans | `wonka.db` | `record_days` after the issue last made progress |
| History of finished issues: tokens per model, sizes, runs, and times, which `wonka status --history` reads | `wonka.db` | Never; written as the pull request's merge or close is recorded |
| Usage of model calls: requests, seconds, and tokens per hour, issue number, role, model, and effort, which `wonka usage` reads | `wonka.db` | Never |
| Active lessons, with the issue each was learned on | `wonka.db` | Kept while `lessons = true`; all of them by the next `clean` once it is `false` |
| Archived lessons, which a compilation replaced | `wonka.db` | `record_days` after they were archived |
| Shared package caches: `.uv-cache`, `.go-cache`, `.npm-cache`, `.cargo-cache` | `<workspace>/<owner>/<repository>/` of the repository whose code the issue runs | With that repository's last issue folder, once no issue runs its code |
| Go build cache of one issue: `.go-build` | `<workspace>/<owner>/<repository>/<number>/` | With the issue's folder |
| Webhook payloads, with issue and comment bodies and logins | `serve_deliveries/pending/` | When the delivery's steps finish; only ids are kept |
| Copies of the database from before a schema change | `wonka.db.v<N>.backup` | `record_days` after they were made |

### 13.2 Choose how long

The [`[retention]` settings](#1614-retention) set how long; each key the config file
sets replaces only that key of the defaults Wonka ships. To keep three days of
clones and a year of records:

```toml
[retention]
clone_days = 3
record_days = 365
```

For **zero retention**, which keeps nothing once an issue finishes:

```toml
[retention]
record_days = 0
lessons = false
```

### 13.3 When data is deleted

- The step that finishes an issue is the `work`, `serve`, or `apply` call
  that finds or makes its pull request merged or closed. It learns from a
  merged pull request's unfinished work before the clone goes.
- A folder that cannot be deleted is logged and left to the next `clean`.
- A clone goes with its records at the latest.
- An unfinished issue, and an issue a running step holds, are never expired.
- With `record_days = 0`, an issue whose pull request was closed without
  merging and still has the `wonka` label is planned again from scratch on the
  next pass; take the label off to stop it.
- `wonka doctor` reports the retention in force, such as `clones deleted when
  an issue finishes, records kept 30 days, lessons kept` or `zero retention`.

`wonka clean` deletes what is due: the clones and records of finished issues,
lessons as above, database copies older than `record_days`, and the caches of a
repository with no issue folder left. With `--purge`, every finished issue's
folder and records are due at once, and every database copy goes.

A `work` pass cleans up once a day, so records expire within a day of their
limit.

### 13.4 What model providers keep

What the model providers keep of the requests Wonka sends is set by the
operator's agreement with each provider, not by Wonka.

## 14. Safety

### 14.1 Where the code runs

Wonka runs the repository's tests, the commands its guidelines and skills name,
and its toolchain's dependency install in a disposable Podman container, so a
hostile issue has much less to reach. Every toolchain's code runs there, in its
own image, and never on your machine.

- The sandbox needs the `podman` and `passt` packages, such as
  `sudo apt-get install podman passt`: `passt` provides the `pasta` command the
  install's network uses, and Podman's package may only recommend it.
- Every container shares the host's kernel unless `[sandbox]` `runtime` names
  another OCI runtime, such as `runsc` once gVisor is installed; run
  `wonka doctor` after setting it.
- `ARCHITECTURE.md` describes that container boundary, the issue label every
  such container carries, the narrowed install network, and when Wonka may
  remove a container left behind.

### 14.2 Sandbox images

No image is named in Wonka's code: each comes from the `[toolchains.<name>]`
tables of the `defaults.toml` that Wonka ships, with the version the repository
declares in the image's tag:

| Toolchain | Shipped image | Version from |
| --- | --- | --- |
| `python` | `ghcr.io/astral-sh/uv:debian`: the current Debian with uv, git, make, and a C compiler, and no Python | None: the install downloads the Python the repository asks for, and its tests then run offline on it |
| `go` | `docker.io/library/golang:{version}`, else `golang:1` | `1.X` from `go.mod`'s `toolchain go1.X…` line, else its `go 1.X…` directive |
| `rust` | `docker.io/library/rust:{version}`, else `rust:1`: cargo and rustc, but neither clippy nor rustfmt | `1.X` from the `channel` of `rust-toolchain.toml`, else `rust-toolchain`, when it names `1.X` or `1.X.Y`; any other channel, such as `stable` or `nightly`, names none |
| `node` | `docker.io/library/node:{version}`, else `node:lts` | One major version, such as `22`, `v22.3.0`, `22.x`, or `^22`, from the first of `.nvmrc`, `.node-version`, and `engines.node` in `package.json` the folder has; any other value, such as `lts/*` or `>=18`, names none |

- **Change an image** by setting the key in your own
  [`[toolchains.<name>]` table](#1617-toolchain-images); it replaces only that key.
  Add system libraries a repository needs in your own image, and set that.
- **Pin Node.** `node:lts` moves to a new major version each October, so a
  repository that must not move pins its version in `.nvmrc`.
- **Links.** A version file that is a symbolic link, or sits under a linked
  folder, names no version, and a `package.json` there is an error.
- **Refresh.** Podman keeps the copy of a tag it pulled first, so `wonka clean`
  pulls every tag of each configured or shipped image found on this machine
  again, printing any pull that fails and cleaning on.

### 14.3 Containers left behind

A killed run or a reboot leaves its containers behind. `serve` and `work` remove
them at startup, and `clean` when it runs.

`wonka doctor` fails while any is left, naming `wonka clean`, and when
`podman ps` fails. It only names a container of Python's or a configured image
without the label, which may be your own; Wonka never removes one.

### 14.4 Workflow files

Wonka never stages, commits or pushes a change under `.github/workflows`, even
one the repository's own code made during an install, a test run, or a guideline
command. An issue whose clone holds one stops with an error naming the clone and
each file, and every later run of it stops the same way until you act:

1. Find what wrote the file.
2. Undo the change in the clone with git (`git -C <clone> status` shows it), or
   delete the issue's folder and branch to start over.

A workflow change you keep with `wonka sandbox --write` stops the issue too.

### 14.5 Package installs

Wonka installs only packages the base branch already has or that were
[approved for the issue](#8-approving-packages). Before each install, it compares
the packages of the lock files, with the build requirements and the settings
that choose where packages come from, with the base branch's. An approval adds
packages only, never a setting.

- Any other package, version, source, or hash stops the issue with an error
  naming it, whoever added it, and so does a lock file that cannot be read.
- Removing a package is fine.
- To add one, change the base branch yourself, then comment `/wonka apply`;
  otherwise undo the change on the issue's branch, or delete the issue's folder
  and branch to start over.

### 14.6 Limit what a hostile issue can do

Wonka's agents cannot install dependencies, touch `.env` or
`.github/workflows`, or run `git` or `gh`, even when a guideline or skill names
them, and security rules steer every prompt. But a hostile issue can still talk a
model into breaking them. So:

- **Cap what it can spend.** Wonka's own limit, `[budget]`
  `max_tokens_per_repository_per_day`, is off by default, counts tokens rather
  than money, and lets a running step finish its round past the limit. So also
  give Wonka a dedicated API key with a spending cap at your model provider.
- **Label only issues you trust, on repositories you trust.** Only comments
  from the roles in `trusted_associations` and the logins in `trusted_logins`
  reach the models, and never Wonka's own.
- **Trust a bot only with care.** On a public repository anyone can mention a
  review bot and have it comment what they want, so a trusted bot lets anyone
  steer Wonka through it.
- **For unattended `work`, list the repositories** in `[github]`
  `repositories`. `[github]` `org` alone trusts every repository of the
  organisation your account can see, and everyone who can label an issue
  there. A GitHub App installed on chosen repositories limits that search the
  same way.
- **Give a cloud host no identity of its own** for unattended `work`, such as
  an instance role, and block the repository's code from the metadata service,
  so that code cannot pick up the host's cloud credentials.
- **Allow images with care.** `[toolchains]` `allowed_images` lets a
  repository's `.wonka.yaml` pick the image your Podman pulls and runs, so
  list only registries and namespaces you trust, never `*`.
- **Read the lessons Wonka prints**, since they reach every later issue.
- **Install a GitHub App only where you trust Wonka**, since its key acts on
  every repository it is installed on. If the key may have leaked, delete it
  under **Private keys**.

## 15. Skills for your own agents

Wonka ships agent skills in the open Agent Skills format
(<https://agentskills.io>), so the coding agent you use beside it, such as
Claude Code, Codex, Gemini CLI, or Kimi Code CLI, can do the same jobs. They
need neither Wonka nor its Python packages; `manage-wonka` and
`review-wonka-pr` read more when they can reach a `wonka` command.

| Skill | What it does |
| --- | --- |
| `manage-wonka` | Hands issues or a whole milestone to Wonka, steers them with `/wonka` commands, and lists Wonka's pull requests waiting for review and what waits for you, across repositories; it posts nothing until you approve |
| `new-project` | Creates a repository for Wonka in an organization where you may create repositories and Wonka's GitHub App is installed, with `AGENTS.md`, `CONTRIBUTING.md`, a `Makefile`, CI, the `wonka` and `question` labels and the first milestone's dependencies, then hands over to `plan-to-issues`; it creates nothing until you approve |
| `open-issue` | Opens a GitHub issue labelled `bug` or `question` for a problem to look at later, following the repository's issue template, after checking for an open duplicate |
| `plan-to-issues` | Turns a project idea into `docs/architecture.md` and GitHub issues grouped into milestones, each an MVP that works end to end, with "blocked by" links so Wonka can work independent issues in parallel; it shows the plan and creates nothing until you approve |
| `review-wonka-pr` | Reviews one of Wonka's pull requests against its issue's acceptance criteria, flags changes nothing asked for and criteria nothing addresses, then approves it, requests changes, has Wonka replan it, or squash-merges it when every merge condition holds; it posts nothing until you approve |

### 15.1 Install the skills

Install them with the command in the README, which downloads them with `curl`
and `tar`, or from a clone of Wonka with `sh skills/install.sh`.

- **Where.** By default into `~/.agents/skills`, the folder Codex, Gemini CLI,
  and other agents share, and `~/.claude/skills` for Claude Code. Give
  `--target <folder>` once per folder to choose others, such as a project's
  `.claude/skills`; when piped, pass options after `sh -s --`.
- **Which version.** A download takes the `main` branch; `--ref <tag>` takes
  a release instead.
- **Updates.** Run the same command again. It replaces only the skills it
  installed, which carry a `.installed-by-wonka` file, leaves any other folder
  of the same name alone, and removes the skills Wonka no longer ships.
- **Agents without a skills folder,** such as a chat app, take a skill as an
  upload: zip its folder under `skills/` and upload that.
- **Remove one** by deleting its folder.

### 15.2 What the skills run

The skills run `gh` for GitHub, with your own login. Besides that:

- `plan-to-issues` runs `python3`, standard library only;
- `new-project` runs `git` and the new project's own tools, such as `uv` for
  Python;
- `manage-wonka` runs the `wonka` command below when there is one;
- `review-wonka-pr` runs that command's `status <issue>` when there is one,
  and `jq` or `python3` to read it.

An agent that cannot run commands gives you the finished text, and for
`open-issue` a link to open it yourself.

### 15.3 Manage Wonka from your agent

With `manage-wonka`, ask your agent to run Wonka for you instead of
labelling and commenting on GitHub yourself.

- **Setup.** Install the skills as above and log `gh` in with your own
  account (`gh auth login`). The skill posts as you, so its `/wonka`
  commands count only if you may command, as [Commands](#75-commands) says.
- **Wonka's data.** Set `WONKA_COMMAND` to the command that runs Wonka with
  its own config, in the environment your agent starts from:
  - a local checkout: `export WONKA_COMMAND='cd ~/wonka && uv run wonka'`;
  - a team server: `export WONKA_COMMAND='ssh wonka-host wonka'`.
- **Without it,** the skill uses `wonka` when it is on `PATH`. That `wonka`
  reads the `.env` of the folder your agent runs in, so it may reach another
  workspace; the skill warns when its `wonka status` misses issues GitHub
  shows Wonka working on.
- **With neither,** everything below still works from `gh` alone, except
  the estimate, logs and lessons, and the skill says so.
- **Estimates.** The skill estimates a milestone itself, from
  `status --history` and the issues and "blocked by" links `gh` reads; Wonka
  makes no model call for it.
- **Reads only.** Through the command it runs only `status`, with
  `--json`, `--history`, `--lessons` or an issue, and `doctor`; it never
  starts `work` or `serve`,
  edits config or lessons, merges, or approves.

#### 15.3.1 Prompts to try

Prompts for Claude Code, and what the skill does with each:

| Prompt | What it does |
| --- | --- |
| "Give acme/shop#42 to Wonka" | Checks the issue is open, unlabelled and asks for one focused change, then asks before adding the `wonka` label |
| "Hand the M2 milestone of acme/shop to Wonka" | Shows the milestone's estimate, the issues it would label and the ones it skips with why, then asks before labelling |
| "Wonka's plan for #42 misses the API docs; replan it" | Writes `/wonka plan` with guidance from what you said, shows the comment, and posts it once you approve; later it checks for Wonka's 👍 or refusal |
| "Cancel Wonka's work on #42", "Have Wonka retry #42" | Shows a `/wonka cancel` or `/wonka apply` comment, and posts it once you approve |
| "Which of Wonka's pull requests wait for my review in acme/shop and acme/api?" | Lists them with issue, size label, draft state, checks, mergeability, review state and age, the ones ready for review first |
| "What waits for me from Wonka?" | Lists stuck issues with their reason, work that stopped unfinished, open questions Wonka filed, broken base branches, and repositories where Wonka may have stopped |
| "Answer Wonka's question in #57: keep the old endpoint" | Shows the answer as a comment, and posts it once you approve |

Every label and comment waits for your approval; reading never does.

### 15.4 Review Wonka's pull requests

With `review-wonka-pr`, ask your agent to review one of Wonka's pull
requests, and to approve, change, replan or merge it, instead of opening
GitHub. It sets up as "Manage Wonka from your agent" says, and posts as you.

- **What it reads.** The pull request's issue, size label, checks and
  mergeability; the unmet items of Wonka's unfinished notice; the
  `## For a person` steps; and the diff. It checks out nothing and runs no
  tests.
- **Where the criteria come from.** With `WONKA_COMMAND` set, or `wonka` on
  `PATH`, from the plan in the issue's log, `wonka status <issue>`, with
  any amendments people's comments made; otherwise from the issue body's
  `## Acceptance criteria`. The summary says which.
- **What it flags.** Changes no criterion asks for, criteria no change
  addresses, and changed files outside the scope the issue names.
- **Your own pull requests.** When Wonka runs with your login, GitHub lets
  you neither approve nor request changes on its pull requests; the skill
  says so, and offers a comment review instead.
- **Whose reviews count.** Wonka follows up only on reviews from the roles in
  `[github]` `trusted_associations`.

#### 15.4.1 When it refuses to merge

It merges one pull request per approval, by squash, at the commit it
reviewed, or adds it to the merge queue when the base branch requires one.
It refuses, and names the condition, when:

- the pull request is a draft;
- a check failed or is still pending; with none reported, it waits when the
  base branch has workflows, and asks you otherwise;
- GitHub reports it not mergeable, or a branch protection rule blocks it;
- a reviewer's latest review asks for changes;
- a `## For a person` step is left that you have not confirmed done.

#### 15.4.2 Prompts to try

| Prompt | What it does |
| --- | --- |
| "Review Wonka's next pull request in acme/shop" | Takes the oldest of Wonka's pull requests ready for review, and shows its summary: each criterion with the changes that address it, what is unmet, the steps left to you, and the flags |
| "Review https://github.com/acme/shop/pull/57" | Shows the same summary for that pull request, and refuses one Wonka did not open |
| "Request changes on #57: keep the old endpoint, and test the empty cart" | Writes a review that requests changes with your comments on the lines they concern, shows it, and posts it once you approve |
| "Wonka went the wrong way on #57; replan it to reuse the cart service" | Writes `/wonka plan` with guidance from what you said, shows the comment, and posts it in the pull request's conversation once you approve |
| "Approve and merge #57" | Approves it, then checks every merge condition again; shows the merge and squash-merges it once you approve, or names the condition that fails |

Every review, comment and merge waits for your approval; reading never does.

## 16. Configuration

### 16.1 Where settings live

| Place | Holds |
| --- | --- |
| `~/.wonka/config.toml`, or the file `WONKA_CONFIG` names | Every setting below; `config.example.toml` lists each with its default |
| `*.toml` in the `profiles` folder beside it | [Model profiles](#164-profiles) |
| `.env` or the environment | [Secrets, and a few switches](#162-environment-variables) |
| `.wonka.yaml` in a repository | [What that repository chooses for itself](#1620-a-repositorys-own-settings) |

- Every setting is optional.
- Relative paths are relative to the config file.
- Numbers are whole and at least 1, unless the setting says that `0` is allowed.
- Any problem with the config file, such as an unknown setting, stops every
  command before anything is cloned.

### 16.2 Environment variables

| Variable | Holds |
| --- | --- |
| `ANTHROPIC_API_KEY`, `OPENAI_API_KEY`, and the like | The key of each model provider you use, as [Built-in providers](#1671-built-in-providers) lists |
| `GH_TOKEN` | The GitHub token for github.com; not needed after `gh auth login`, nor with a GitHub App |
| `GH_ENTERPRISE_TOKEN` | The GitHub token for the host `[github]` `url` names; not needed after `gh auth login --hostname <host>` |
| `WONKA_WEBHOOK_SECRET` | The secret of the webhook `wonka serve` receives |
| `WONKA_CONFIG` | The path of the config file, which must then exist |
| `WONKA_MODEL` | [A one-off model](#168-a-one-off-model) |
| `WONKA_DEV` | Dev mode, which `CONTRIBUTING.md` describes |

An empty value in `.env` counts as unset.

### 16.3 Choose models

Three sections choose the models, each answering one question:

| Section | Answers |
| --- | --- |
| `profiles/*.toml` `[<name>]` | [Which model, and how it is tuned](#164-profiles) |
| `[roles]` | [Which profile each role runs](#165-roles) |
| `[max_agent_steps]` | [How many steps each role's agent may take](#166-step-limits) |

Inside the config file, a model is always a profile or `<provider>:<model>`,
never guessed, so a typo is an error.

#### 16.3.1 Example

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

### 16.4 Profiles

Each `*.toml` file in the `profiles` folder beside the config file holds
profiles, one table each, named after the profile. Split them however suits you,
such as one file per provider.

| Setting in `[<name>]` | Default | Meaning |
| --- | --- | --- |
| `provider` | Required | A [built-in provider](#1671-built-in-providers), or one your config file describes |
| `model` | Required | The model's name, as the provider writes it |
| `reasoning_effort` | `medium` | [How hard the model reasons](#1641-reasoning-effort); `false` leaves it out of requests |
| `efforts` | None | Other names for effort levels, for this profile only, such as `{ xhigh = "high", max = "high" }` |
| `timeout_seconds` | `120` | How long a model request may wait for the next piece of its answer |
| `max_retries` | `3` | Retries of a request that fails before its answer begins; `0` turns them off |
| `max_output_tokens` | The provider's | The most tokens one answer may take: 32,768 for `mimo`, 65,536 for `deepseek`, `qwen`, and `zai`, the client's own for the others |

- Two profiles may run the same model with different tuning.
- A name may not contain `:`, and one defined in two files is an error.
- **What is retried:** a 429, a 5xx, a lost connection, or a timeout, after
  waiting for `Retry-After` or 5 to 60 seconds. A 429 for a spent quota or
  credit is not retried.

#### 16.4.1 Reasoning effort

`reasoning_effort` takes `none`, `minimal`, `low`, `medium`, `high`, `xhigh`, or
`max` for every provider. Some have fewer levels, and get their nearest one,
rounding up:

| Provider | Levels |
| --- | --- |
| Moonshot, DeepSeek, Z.ai | Kimi K3, DeepSeek V4, and GLM-5.3 accept only `low`, `high`, and `max` |
| Gemini | Stops at `high`, so `xhigh` and `max` send that; `none` sends `minimal` |
| OpenRouter | Stops at `xhigh`, so `max` sends that |
| Anthropic, Qwen Cloud | `none` and `minimal` send `low`; Qwen Cloud itself maps `high` and `max` to `xhigh` on Qwen 3.8 |

### 16.5 Roles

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

### 16.6 Step limits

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

### 16.7 Providers

#### 16.7.1 Built-in providers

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
| `ollama` | [Local models](#169-local-models-with-ollama) | None |

#### 16.7.2 Provider settings

Describe any other server, such as vLLM or a company gateway, in a
`[providers.<name>]` table, as `[providers.gateway]` does in the
[example](#1631-example):

| Setting in `[providers.<name>]` | Default | Meaning |
| --- | --- | --- |
| `api` | Required | The API the server speaks: `openai-chat`, `openai-responses`, `anthropic`, or `gemini` |
| `base_url` | The API's own address | The server's address; required for `openai-chat` |
| `api_key_env` | None | The variable that holds the key, whose name must end in `_KEY`, `_TOKEN`, or `_SECRET`. The key itself never goes in the file |

A table named after a built-in provider changes only the fields it sets.

#### 16.7.3 Regions and plans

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

### 16.8 A one-off model

#### 16.8.1 With `WONKA_MODEL`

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

#### 16.8.2 With `--profile`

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

### 16.9 Local models with Ollama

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

### 16.10 GitHub

Every setting here goes in the `[github]` table.

#### 16.10.1 Issues and repositories

| Setting | Default | Meaning |
| --- | --- | --- |
| `url` | `https://github.com` | Web address of the GitHub host issues and repositories live on; see [GitHub Enterprise](#184-github-enterprise) |
| `repositories` | Unset | `<owner>/<repository>` list `wonka work` takes when given none; wins over `org` |
| `org` | Unset | Organisation or user whose repositories `wonka work` takes when given none |
| `code_repositories` | Unset | `<owner>/<repository>` list that issues may change [instead of their own repository](#79-code-in-other-repositories) |
| `label` | `wonka` | Label of the issues `wonka work` takes |
| `status_label_prefix` | `wk-` | Prefix of Wonka's [status labels](#74-status-labels); `""` for none. It may not start with the `label` and a colon |
| `max_open_pull_requests` | `5` | Open pull requests in a repository at which `wonka work` [starts no other issue](#78-limit-open-pull-requests) |

#### 16.10.2 Branch settings

| Setting | Default | Meaning |
| --- | --- | --- |
| `branch_prefix` | `wonka/` | Prefix of the [branches Wonka owns](#511-the-branches-wonka-owns), and may force-push |
| `base_branch` | Unset | Branch Wonka's work starts from and its pull requests target, such as `develop`; unset, the repository's default branch |
| `branch_update` | `rebase` | How a branch behind the base branch [catches up](#63-keeping-up-with-the-base-branch): `rebase` or `merge` |

#### 16.10.3 Pull request settings

| Setting | Default | Meaning |
| --- | --- | --- |
| `draft` | `until-green` | When a pull request is a [draft](#52-drafts): `until-green`, until its checks pass; `always`; or `never` |
| `squash` | `true` | [Squash](#53-squashing) the branch into one commit when Wonka first marks it ready; `false` keeps every commit |
| `auto_merge` | `never` | Largest measured size of green, fully Wonka-authored pull request Wonka [merges](#54-merging-small-pull-requests), or adds to the merge queue where the base branch requires one: `never`, `S`, `M`, or `yolo` for any size |
| `skip_checks` | `[".github/dependabot.yml"]` | CI checks and commit statuses to ignore, `*` as wildcard, such as `["deploy-*"]`; setting it replaces the default |

#### 16.10.4 Comment settings

| Setting | Default | Meaning |
| --- | --- | --- |
| `trusted_associations` | `["OWNER", "MEMBER", "COLLABORATOR"]` | Repository roles whose [comments Wonka reads](#64-whose-comments-count) and whose commands it takes; any non-empty list of these three |
| `trusted_logins` | `[]` | Logins whose comments Wonka reads whatever their role, such as `["coderabbitai[bot]"]` |
| `max_bot_runs` | `3` | Runs in a row started only by bots' comments, after which bots are ignored on that pull request |
| `resolve_threads` | `bots` | [Threads Wonka resolves](#65-review-threads) after changing code for them: `bots`, those a bot started; `always`; or `never` |

#### 16.10.5 Identity settings

| Setting | Default | Meaning |
| --- | --- | --- |
| `app_id` | Unset | ID of the [GitHub App](#183-give-wonka-its-own-identity) to act as, instead of the owner of the `gh` token; needs `app_key_file` |
| `app_key_file` | Unset | Path of that App's private key, a `.pem` file; needs `app_id` |
| `commit_email_domain` | Unset | Commit as `wonka-bot@<domain>` instead of `wonka-bot@noreply.invalid`; an error with an App, whose commits use its own address |

### 16.11 Apply

Every setting here goes in the `[apply]` table and limits one run:

| Setting | Default | Meaning |
| --- | --- | --- |
| `max_rounds` | `5` | Rounds per call, and conflict attempts per commit |
| `command_timeout_seconds` | `300` | Time limit of one test, git, install, or agent command |
| `agent_timeout_seconds` | `3600` | Time limit of one agent: a planning, or one round's implementation, review, refactor, or conflict resolution. Unlike a profile's `timeout_seconds`, it also stops a model that keeps answering |
| `max_opened_issues` | `3` | Bug or question [issues one run may open for later](#66-issues-for-later) |
| `work_filed_bugs` | `false` | Give the bugs a run files the `wonka` label, unless the run works on a filed issue |

### 16.12 Budget

| Setting in `[budget]` | Default | Meaning |
| --- | --- | --- |
| `max_tokens_per_repository_per_day` | Unset | Tokens issues changing one repository may spend in a UTC day; at the limit no new step starts, and running steps stop at their next round boundary. Unset, no limit |

It counts every kind of token, as [Token usage](#112-token-usage) explains.

### 16.13 Serve

| Setting in `[serve]` | Default | Meaning |
| --- | --- | --- |
| `address` | `127.0.0.1:8080` | Host and port `wonka serve` listens on |
| `workers` | `2` | Issues `wonka serve` acts on at once; `1` takes them one at a time. `wonka status --history` reports it |
| `shutdown_seconds` | `60` | Seconds running actions get to finish once `wonka serve` is asked to stop |

### 16.14 Retention

| Setting in `[retention]` | Default | Meaning |
| --- | --- | --- |
| `clone_days` | `0` | Days a finished issue's folder of clones is kept; `0` deletes it as the step that finishes the issue ends |
| `record_days` | `30` | Days a finished issue's log and plan, archived lessons, and database copies are kept; `0` deletes the log and plan with the clone |
| `lessons` | `true` | `false` learns and compiles no lessons, gives agents none, and has `clean` forget every lesson kept |

[Data Wonka keeps](#13-data-wonka-keeps) lists what each one covers.

### 16.15 Dependencies

`[dependencies]` sets which new packages Wonka
[installs](#8-approving-packages), and how strictly it checks them.

| Setting in `[dependencies]` | Default | Meaning |
| --- | --- | --- |
| `new_packages` | `auto` | [What Wonka does](#16151-choose-who-approves-packages) when an issue needs a package, or a version of one, that the base branch does not have |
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

#### 16.15.1 Choose who approves packages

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

#### 16.15.2 Malware

No setting lets a package through whose report marks it as malware: a person
would have to accept that report by its ID. Some malware is reported without
that mark and counts as an ordinary vulnerability, so below `refuse_severity` it
is only listed.

### 16.16 Sandbox

| Setting in `[sandbox]` | Default | Meaning |
| --- | --- | --- |
| `runtime` | Unset: Podman's default | OCI runtime every container runs under, a name Podman knows or a path, such as `runsc` for gVisor, which puts a user-space kernel between the repository's code and the host's |

`wonka doctor` checks that Podman finds it and probes the image under it.

### 16.17 Toolchain images

These apply to every repository of a toolchain: `python`, `go`, `node`, or
`rust`.

| Setting | Default | Meaning |
| --- | --- | --- |
| `[toolchains.<name>]` `image` | The shipped image, as [Sandbox images](#142-sandbox-images) lists | Podman image the toolchain's install, tests, and guideline commands run in |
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

### 16.18 Repository overrides

A `[repositories."<owner>/<repository>"]` table overrides the
[toolchain](#17-toolchains) Wonka detects in one repository:

| Setting | Default | Meaning |
| --- | --- | --- |
| `image` | The toolchain's | Podman image the root's code runs in. `{version}` works as in [Toolchain images](#1617-toolchain-images), except for a root no toolchain's files name |
| `install` | Detected | Command that installs the root's dependencies |
| `test` | Detected | Command that runs the root's tests |
| `lint` | Detected | List of commands that lint the root; `[]` removes them |
| `folders` | Every top-level folder | Folders, relative to the root, that may hold a toolchain besides the root's, such as `["apps/web"]`; they replace the top-level ones |

Any other field stops every command.

### 16.19 Paths

| Setting in `[paths]` | Default | Meaning |
| --- | --- | --- |
| `workspace` | `~/.wonka/workspace` | Folder of the issue folders, and of the database unless `database` is set, as [Workspace](#12-workspace) describes |
| `database` | `<workspace>/wonka.db` | The database file, which keeps every issue's log, history, and usage |
| `prompts` | `~/.wonka/prompts` | Folder of [prompt overrides](#1621-prompts) |

### 16.20 A repository's own settings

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

#### 16.20.1 How the file is read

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

#### 16.20.2 Keys a repository can set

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

#### 16.20.3 Settings only you can set

Every other setting is yours alone and an error in the file:

- the budget, timeouts, `max_rounds`, and `max_agent_steps`;
- trusted associations and logins, `max_bot_runs`, and
  `max_open_pull_requests`;
- the label and branch prefix;
- toolchain commands, `default_version`, and `allowed_images`;
- the App, and paths.

An image the file names is refused at the step, and yours runs, when the
folder's own version no longer matches `allowed_images`.

### 16.21 Prompts

A file in the prompts folder replaces the packaged prompt of the same name
entirely: `plan.md`, `implement.md`, `review.md`, `refactor.md`, `rebase.md`,
`pull_request.md`, `commit.md`, `triage.md`, `reply.md`, `lessons.md`,
`compile_lessons.md`, and `step_report.md`, which reports a round that ended
at its step or time limit.

The security rules that come before every prompt cannot be replaced;
`wonka doctor` fails on a `security.md` in the folder.

#### 16.21.1 Write your own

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

## 17. Toolchains

A toolchain is the image and the commands that install, test, lint, and
type-check the code of one folder of a repository.

### 17.1 How toolchains are detected

Wonka detects each from the clone before any model call, and again after every
round, in the repository's root and in each top-level folder git does not
ignore:

| Files in the folder | Toolchain |
| --- | --- |
| `uv.lock` | Python: `uv sync --frozen`, pytest, and Ruff |
| `go.mod` without a `uv.lock` | Go: `go mod download` and `go test ./...`, both only in the sandbox |
| `Cargo.lock` without either | Rust: `cargo fetch --locked` and `cargo test --workspace --locked`, both only in the sandbox |
| `package-lock.json` without any of them | Node: `npm ci`, `npm test` with `CI=true`, `npm run lint` when `package.json` defines it, and a type check when the folder has a `tsconfig.json`, all only in the sandbox |

`wonka doctor` lists each folder's toolchain and compares GitHub's count of the
repository's languages with them. Python, Go, Rust, JavaScript, or TypeScript
making up a tenth of the code with no toolchain to run it is a warning, and
planning logs the same warning.

### 17.2 Repositories with several toolchains

A repository can have several: a Python API at the root with a Node app in
`web/` gets both.

- Each installs and runs its tests in its own folder and its own image, and a
  round passes only when every toolchain's tests and type check pass.
- Agents name the folder of each test or lint command they run. A command the
  guidelines or skills permit runs at the root, in the image of the folder the
  agent names, so `make web-test` can reach the npm of `web/`'s image.
- A folder whose lock file a round adds is installed before that round's tests,
  if [the base branch approved its packages](#145-package-installs).

For a toolchain deeper than a top-level folder, list its folder; the list
replaces the top-level folders:

```toml
[repositories."acme/widgets"]
folders = ["apps/web"]
```

### 17.3 Node folders

- A folder without a `test` script is installed and linted, but has no tests to
  run; Wonka stops before any model call only when no toolchain has tests.
- Wonka also stops when the `.gitignore` does not ignore a Node folder's
  `node_modules`, which Wonka would otherwise commit.
- Jest starts a worker per host CPU, since the container's CPU limit does not
  change the count it sees, so add `--maxWorkers` to the test script if its
  tests run out of memory.

A Node folder with a `tsconfig.json` is type-checked after every round, and a
type error fails the round as a failing test does:

- With a `typecheck` script in `package.json`, the check is `npm run typecheck`.
- Otherwise it is the folder's own compiler, which never emits files:
  `npx --no-install tsc --noEmit`.
- A `tsconfig.json` with `references` is checked in build mode instead,
  `npx --no-install tsc -b --noEmit`, so every referenced project is checked.
  This needs TypeScript 5.6 or later.
- Build mode cannot check a referenced project that must emit, such as one with
  `composite`. Such a folder needs a `typecheck` script, such as `tsc -b`.
- Files the check writes, such as `.tsbuildinfo`, are removed after it runs.

### 17.4 Rust folders

- The install fetches the crates into a cargo home the repository's issues
  share. The tests and the guidelines' commands then run offline on it, with the
  image's own Rust toolchain, whatever patch version or components a
  `rust-toolchain.toml` names.
- `--locked` keeps `Cargo.lock` as committed.
- Wonka stops before any model call when the root has a `Cargo.toml` but no
  `Cargo.lock`, naming both and the repository's section.
- It also stops when the `.gitignore` does not ignore a Rust folder's `target`,
  which agents can neither read nor write.
- The shipped image has neither clippy nor rustfmt, so Rust has no lint commands
  until the repository's section sets an image with them and
  `lint = ["cargo clippy --workspace --locked", "cargo fmt --check"]`.

### 17.5 Repositories with no toolchain

A repository with none of these files in any of those folders stops with a
message naming `[repositories."<owner>/<repository>"]`, since nothing says what
runs its code, until [that section](#1618-repository-overrides) sets its `install`,
`test`, and `image`, which it runs in.

A `package.json` without a `package-lock.json`, such as one for pnpm or Yarn, is
such a repository, and its image must hold that package manager.

### 17.6 Change the detected commands

The section also changes the detected values, for the root's toolchain only, for
a repository whose tests need a flag, say:

```toml
[repositories."acme/widgets"]
test = "pytest -q"
lint = ["ruff check", "ruff format"]
```

### 17.7 Commands agents may run

The toolchains also decide which commands agents may run:

- each one's test command, lint commands, and type check, in its folder;
- the commands the guidelines write as code;
- those the skills' `allowed-tools` permit.

The guidelines and skills are read when an agent starts, so one an agent writes
permits it nothing.

## 18. GitHub access

### 18.1 Tokens

A token needs:

- **Issues read and write,** for `work`'s status comment, notices, and replies,
  and for the sub-issues and blocked-by links of a split. A user's token also
  needs at least the triage role for those links.
- **Commit statuses read.** Without it, Wonka treats the CI results as
  unreadable.

A fine-grained token works except for CI checks, which it cannot read: Wonka
then skips fixing failed checks and, under `until-green`, leaves the pull
request a draft.

### 18.2 Commit identity

- Commits are authored as `wonka[bot]`, and pull requests and replies are
  signed `— wonka[bot]`.
- GitHub still shows the token's owner as the one who pushed and commented,
  and will not let that person approve the pull requests. So a team should not
  use a developer's token: use a machine user's, or give Wonka its own identity.
- Commits use `wonka-bot@noreply.invalid`; set `[github]`
  `commit_email_domain` when a ruleset requires your domain.

### 18.3 Give Wonka its own identity

A GitHub App gives Wonka its own account, whose pull requests you review and
approve like anyone's.

1. Create it under **Settings → Developer settings → GitHub Apps → New GitHub
   App** (the organization's settings for an organization), with **Only on
   this account**.
   - Turn **Webhook** off, unless `wonka serve` receives the App's
     deliveries; then set it as [Act on webhooks](#95-act-on-webhooks) says.
   - Grant repository permissions: Contents, Issues, and Pull requests read
     and write; Checks, Actions, and Commit statuses read. Add Workflows read
     and write only if GitHub refuses a push that brings in workflow changes.
2. Note the **App ID** and generate a private key. Keep the `.pem` outside any
   repository, such as `~/.wonka/app.pem`, with `chmod 600`.
3. Install the App on the repositories Wonka works on.
4. Set both in the config file:

   ```toml
   [github]
   app_id = 123456
   app_key_file = "~/.wonka/app.pem"
   ```

Then:

- Every request, clone, and push uses a short-lived token of that
  installation, limited to the one repository; `GH_TOKEN` is not used.
- Commits are authored as `<app-slug>[bot]`, and posts are signed with it.
- A wrong ID or key, or a repository without the App, stops the command before
  anything is cloned.

To require a review, add a branch ruleset on the base branch with **Require a
pull request before merging** and one approval.

### 18.4 GitHub Enterprise

Set `[github]` `url` to the host's web address:

| Host | Example |
| --- | --- |
| GitHub Enterprise Server | `https://github.acme.com` |
| GitHub Enterprise Cloud with data residency | `https://acme.ghe.com` |

- Issue URLs must then be on that host, and one install works with that host
  only.
- Sign in with `gh auth login --hostname github.acme.com`, or set
  `GH_ENTERPRISE_TOKEN` in `.env`; `GH_TOKEN` is for github.com only.
- Once `url` is set, `wonka setup` checks and offers the login for that host,
  and creates labels there.
- A GitHub App works the same way there: create and install it on the
  Enterprise host, as above, and set `app_id` and `app_key_file`. Its commits
  use that host's noreply address.
