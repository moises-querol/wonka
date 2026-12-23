# Lessons

Wonka learns from what went wrong on a repository so later issues avoid it.
Each lesson is a line starting `- Always` or `- Never`, kept in Wonka's
database for the repository the issue changed, in one of two kinds:

| Kind | Learned from |
| --- | --- |
| `implement` | Rounds whose tests or review failed, and failed CI checks. Learned once the work publishes, or, for work that stopped unfinished, once Wonka records its pull request merged; a pull request closed without merging teaches nothing |
| `review` | Pull request comments that asked for a change |

## How lessons are added and used

- At most three are added per run, each ending with its issue, such as
  `(#42)`, or `(acme/tracker#42)` for an issue of another repository.
- Wonka prints how many it added and of which kind; `--debug` prints each one.
- Every agent follows them, and the review checks the review lessons as one
  more criterion.

`wonka status --lessons <owner>/<repository>` prints a repository's lessons
of each kind. They cannot be edited for now. Wonka keeps at most 40 of each kind.

## How lessons are compiled

When a kind has no room for three more, Wonka compiles its older lessons before
learning:

- One model call rewrites them as at most half as many, each ending
  `(compiled)`, merging the ones that say the same thing.
- The newest 20 lessons Wonka learned, and any lesson without `(#…)` or
  `(compiled)`, stay as they are.
- The lessons it replaced are archived in the database, which no agent reads.
  How long they stay, and how to turn lessons off, is in
  [Data Wonka keeps](data.md).
- A compilation that is not all valid lessons, or has too many, changes
  nothing.
