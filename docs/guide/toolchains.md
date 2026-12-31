# Toolchains

A toolchain is the image and the commands that install, test, lint, and
type-check the code of one folder of a repository.

## How toolchains are detected

Wonka detects each from the clone before any model call, and again after every
round, in the repository's root and in each top-level folder git does not
ignore:

| Files in the folder | Toolchain |
| --- | --- |
| `uv.lock` | Python: `uv sync --frozen`, pytest, and Ruff |
| `go.mod` without a `uv.lock` | Go: `go mod download` and `go test ./...`, both only in the sandbox |
| `Cargo.lock` without either | Rust: `cargo fetch --locked` and `cargo test --workspace --locked`, both only in the sandbox |
| `package-lock.json` without any of them | Node: `npm ci`, `npm test` with `CI=true`, `npm run lint` when `package.json` defines it, and a type check when the folder has a `tsconfig.json`, all only in the sandbox |

`wonka doctor` lists each folder's toolchain and compares the code host's count
of the repository's languages with them. Python, Go, Rust, JavaScript, or
TypeScript making up a tenth of the code with no toolchain to run it is a
warning, and planning logs the same warning.

## Repositories with several toolchains

A repository can have several: a Python API at the root with a Node app in
`web/` gets both.

- Each installs and runs its tests in its own folder and its own image, and a
  round passes only when every toolchain's tests and type check pass.
- Agents name the folder of each test or lint command they run. A command the
  guidelines or skills permit runs at the root, in the image of the folder the
  agent names, so `make web-test` can reach the npm of `web/`'s image.
- A folder whose lock file a round adds is installed before that round's tests,
  if [the base branch approved its packages](safety.md#package-installs).

For a toolchain deeper than a top-level folder, list its folder; the list
replaces the top-level folders:

```toml
[repositories."acme/widgets"]
folders = ["apps/web"]
```

## Node folders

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

## Rust folders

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

## Repositories with no toolchain

A repository with none of these files in any of those folders stops with a
message naming `[repositories."<owner>/<repository>"]`, since nothing says what
runs its code, until [that section](configuration.md#repository-overrides) sets its `install`,
`test`, and `image`, which it runs in.

A `package.json` without a `package-lock.json`, such as one for pnpm or Yarn, is
such a repository, and its image must hold that package manager.

## Change the detected commands

The section also changes the detected values, for the root's toolchain only, for
a repository whose tests need a flag, say:

```toml
[repositories."acme/widgets"]
test = "pytest -q"
lint = ["ruff check", "ruff format"]
```

## Commands agents may run

The toolchains also decide which commands agents may run:

- each one's test command, lint commands, and type check, in its folder;
- the commands the guidelines write as code;
- those the skills' `allowed-tools` permit.

The guidelines and skills are read when an agent starts, so one an agent writes
permits it nothing.
