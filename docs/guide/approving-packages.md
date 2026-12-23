# Approving packages

When a plan lists packages under `## Dependencies`, Wonka installs them only
once the exact result is approved.

## How an approval works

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

## Failed checks you can accept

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

## What an approval covers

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

## Python packages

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

## Node packages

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

## Go modules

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

## Rust crates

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
