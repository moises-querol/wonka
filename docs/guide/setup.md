# Set up in detail

## Run setup

```bash
wonka setup
```

### What setup asks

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

### What setup writes

Then it lists every change it will make and writes nothing until you confirm;
Ctrl+C before then leaves every file as it was.

| File | Holds | Started from |
| --- | --- | --- |
| `~/.wonka/config.toml`, or the one `WONKA_CONFIG` names | The settings | `config.example.toml` |
| `~/.wonka/.env`, readable by you alone (mode 0600) | The key; keys never go in the config file | `.env.example` |
| `profiles/example.toml` beside the config file, only when the `profiles` folder is missing | Commented-out profiles, which add none until you copy them | `profiles/example.toml` |

After writing the config file, or finding nothing to change, it says that
every role runs the model you chose, and names the `profiles` folder where
[Profiles](configuration.md#profiles), named in `[roles]`, give a role its own model and
tuning. A missing folder is a change it lists before writing; it never
replaces a file already in that folder.

It installs Tab completion for your shell, as
[Shell completion](#shell-completion) says, then ends with the local
`wonka doctor` checks and offers one small request to check the model and its
key. Once all pass, it names the `wonka plan` command to run next.

### Run setup again

Each current value is the default, and an empty answer keeps it. Setup changes
only the settings you answer differently, each on its own line, and keeps
everything else in the file.

### Set up without prompts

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

### When setup is offered

`plan`, `apply`, `work`, and `serve` run on a terminal offer to run setup when
the config file, the model's key, or a GitHub login is missing, then go on.
`install.sh` runs `wonka setup` at the end on a terminal; without one it prints
one line telling you to run it yourself.

## Which .env file wins

1. A value already in the environment.
2. The `.env` found from the folder you run Wonka in.
3. `~/.wonka/.env`.

A variable left empty in the first two, as `.env.example` leaves every key, does
not win over `~/.wonka/.env`.

## Check the setup

```bash
wonka doctor [issue-or-repository-url] [--models]
```

Each line is `PASS`, `WARN`, `FAIL`, or `NOT VERIFIED`, and a warning or a
failure names what to fix. It exits 1 if any line fails.

### What doctor always checks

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
- **Retention:** the one in force, as [Data Wonka keeps](data.md)
  describes.
- **Package checks:** that this host reaches OSV, PyPI, the npm registry,
  Go's module proxy, checksum database, and index, and crates.io's index,
  unless `[dependencies]` `new_packages` is `never`.
- **Background services:** the systemd units, when installed: that they are
  active, start at boot without a login, match this version's, and do not run
  beside a crontab's `wonka work`.
- **Roles:** each role's profile, model, effort, step limit, and key.

### What doctor checks with a URL

- **Read access:** issue and comments, pull requests, check runs and commit
  statuses, and clone access.
- **Required checks:** the status checks the base branch requires, or a
  warning that says why they cannot be read.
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

### What doctor checks with --models

One small request per model, proving the key, the model name, and tool calling.

### What doctor leaves alone

Doctor redacts credentials, never clones or runs repository code, and changes
nothing but creating the workspace folder when it is missing. Push and pull
request creation always show `NOT VERIFIED`, since a read-only check cannot
prove them.

## Shell completion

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

## Uninstall

The installer installs Wonka with uv, so remove it with uv. Then delete
`~/.wonka`, which holds its settings, keys, and records, if you want them gone
too, and the completion file that [Shell completion](#shell-completion) names.
If systemd runs Wonka, stop and delete its units first:

```bash
systemctl --user disable --now wonka-serve.service wonka-work.timer
rm -f ~/.config/systemd/user/wonka-*
systemctl --user daemon-reload
uv tool uninstall wonka-factory
rm -rf ~/.wonka
```
