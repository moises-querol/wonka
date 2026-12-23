# Get started

## First steps

You need Wonka installed and a repository that meets the requirements; the
README lists both. Then:

1. **Configure it.** `wonka setup` asks for your GitHub login and your model,
   and checks the result.
2. **Try one issue** by hand, as the README shows: check the repository,
   then plan and apply the issue.
3. **Turn it on for everyone** as [Run Wonka for your team](run-for-your-team.md)
   says.

## Short flags and hidden commands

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
    as [Change the schema by hand](workspace.md#change-the-schema-by-hand) says;
  - `clean` is for a clean-up by hand and for `--purge`, since a `work`
    pass cleans up once a day, as [Clean up](workspace.md#clean-up) says.

## Name an issue or a repository

- A command that takes an issue takes `<owner>/<repository>#<number>`,
  `<owner>/<repository>/<number>`, or the issue's URL, such as
  `https://github.com/acme/widgets/issues/42`.
- A command that takes a repository takes `<owner>/<repository>`, or its URL
  with or without `.git`.
- Both are on the host `[github]` `url` names, github.com by default, as
  [GitHub access](github-access.md) says. A URL on another host is refused,
  and the error names both.
- `acme/widgets#42` needs no quotes in bash or zsh, since `#` starts a
  comment only at the start of a word. Quote it in zsh with `EXTENDED_GLOB`
  set: `wonka plan 'acme/widgets#42'`.
