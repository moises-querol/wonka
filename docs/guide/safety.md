# Safety

## Where the code runs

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
- A separate unprivileged user instead of `--userns=keep-id` was evaluated and
  rejected; `ARCHITECTURE.md` records why.
- `ARCHITECTURE.md` describes that container boundary, the issue label every
  such container carries, the narrowed install network, and when Wonka may
  remove a container left behind.
- **Route the install through a proxy.** `[sandbox]` `install_proxy` keeps an
  install to the proxy it names, with private, link-local, and metadata
  addresses of IPv4 and IPv6 out of reach. An install stops, rather than run
  with a wider network, when pasta cannot enforce that. The setting's format is
  in [Configuration](configuration.md#sandbox).

## Sandbox images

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
  [`[toolchains.<name>]` table](configuration.md#toolchain-images); it replaces only that key.
  Add system libraries a repository needs in your own image, and set that.
- **Pin Node.** `node:lts` moves to a new major version each October, so a
  repository that must not move pins its version in `.nvmrc`.
- **Links.** A version file that is a symbolic link, or sits under a linked
  folder, names no version, and a `package.json` there is an error.
- **Refresh.** Podman keeps the copy of a tag it pulled first, so `wonka clean`
  pulls every tag of each configured or shipped image found on this machine
  again, printing any pull that fails and cleaning on.

## Containers left behind

A killed run or a reboot leaves its containers behind. `serve` and `work` remove
them at startup, and `clean` when it runs.

`wonka doctor` fails while any is left, naming `wonka clean`, and when
`podman ps` fails. It only names a container of Python's or a configured image
without the label, which may be your own; Wonka never removes one.

## Workflow files

Wonka never stages, commits or pushes a change under `.github/workflows`, even
one the repository's own code made during an install, a test run, or a guideline
command. An issue whose clone holds one stops with an error naming the clone and
each file, and every later run of it stops the same way until you act:

1. Find what wrote the file.
2. Undo the change in the clone with git (`git -C <clone> status` shows it), or
   delete the issue's folder and branch to start over.

A workflow change you keep with `wonka sandbox --write` stops the issue too.

## Submodules and nested repositories

Wonka does not check out submodules, so their folders are empty in its clone,
and what your code imports from one is missing when the tests run. Agents are
told which paths are submodules and cannot edit them. A plan that needs a change
inside one says so for a person to make.

An issue stops with an error that names each path and what is wrong with it when
the repository's code or Wonka's own commits leave one of these:

- a submodule added, removed, or moved to another commit. A move that the base
  branch or a person's commit made is fine, but not one where both moved the
  same submodule to different commits;
- a file added, changed, or deleted inside a submodule's folder;
- a git repository inside the clone that git does not ignore, such as one a
  scaffolder made with `git init`, since git would commit it without its files.

Every later run stops the same way until you act:

1. Find what made the change.
2. Undo it in the clone: empty the submodule's folder, or delete the new
   repository's `.git` to keep its files as part of the work. `git status` does
   not show files in a submodule's folder. Or delete the issue's folder and
   branch to start over.
3. When both sides moved a submodule, update the pull request's branch yourself.

A repository your tests create on purpose belongs in a temporary folder, or in
one `.gitignore` lists.

## Package installs

Wonka installs only packages the base branch already has or that were
[approved for the issue](approving-packages.md). Before each install, it compares
the packages of the lock files, with the build requirements and the settings
that choose where packages come from, with the base branch's. An approval adds
packages only, never a setting.

- Any other package, version, source, or hash stops the issue with an error
  naming it, whoever added it, and so does a lock file that cannot be read.
- Removing a package is fine.
- To add one, change the base branch yourself, then comment `/wonka apply`;
  otherwise undo the change on the issue's branch, or delete the issue's folder
  and branch to start over.

## Limit what a hostile issue can do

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
