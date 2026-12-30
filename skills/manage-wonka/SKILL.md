---
name: manage-wonka
description: Hand GitHub issues to Wonka, steer its work and follow it across repositories, using gh with the user's own login and the wonka command when one is reachable. Use when the user wants to give an issue or a whole milestone to Wonka, re-plan, retry or cancel Wonka's work, answer a question Wonka asked, or asks what Wonka is doing, which of its pull requests wait for review, what is stuck, or what waits for them.
license: Apache-2.0
metadata:
  source: https://github.com/moises-querol/wonka
---

# Manage Wonka

Run Wonka for the user from here, with the GitHub CLI (`gh`) and their own
login: hand it issues, steer it with `/wonka` commands, and report what it
does and what waits for a person. Never use other credentials.

Reading is free. Posting is not: show the exact label change or comment and
wait for the user's approval before each one, because every post reaches
Wonka and notifies the people watching the issue.

## 1. Find what to work with

- **Repositories**: the ones the user names, as `<owner>/<repo>`. Without
  any, take `<owner>/<repo>` from `git remote get-url origin`, or ask.
- **Labels**: the trigger label is `wonka` and status labels start with
  `wk-` unless the team changed `[github]` `label` or
  `status_label_prefix`. Check with
  `gh label list -R <repo> --limit 200 --json name --jq '.[].name'`: when
  there is no `wk-planned` but another `<prefix>planned` label, use that
  prefix, and ask the user when the trigger label is unclear. The steps
  below write the defaults.
- **Wonka's work**: its branches start with `wonka/` (`[github]`
  `branch_prefix`), and its comments end with an HTML marker:
  `<!-- wonka:status -->` on the status comment it keeps on each issue,
  `<!-- wonka:filed -->` on the issues it opens for later.
- **The `wonka` command**: Wonka's own data lives where Wonka runs, so use
  the command the user set in `WONKA_COMMAND`, such as
  `cd ~/wonka && uv run wonka` or `ssh wonka-host wonka`. When it is unset,
  use `wonka` if `command -v wonka` finds it. Below, `wonka <subcommand>`
  means that command. With neither, work from `gh` alone, and say once that
  Wonka's logs, lessons and history are out of reach.

## 2. Hand over work

The user names one issue, or a milestone of a repository. For a milestone,
list its open issues:

```bash
gh issue list -R <repo> --milestone "<milestone>" --state open --limit 200 --json number,title,labels,body,url
```

For one issue, use `gh issue view <n> -R <repo> --json number,title,state,labels,body,url`.

Take an issue only when all of these hold, and skip it otherwise with the
reason:

- it is open, and not a pull request;
- it does not carry `wonka` yet;
- it asks for one focused change with a clear outcome, not a vague goal, a
  question, an epic of unrelated parts, or work only a person can do.

When the user hands over a milestone, show its estimate first, as
"Estimate a milestone" below says.

Show the issues to label and the skipped ones with their reasons, and wait.
Once approved, for each issue:

```bash
gh label create wonka -R <repo> 2>/dev/null || true
gh issue edit <n> -R <repo> --add-label wonka
```

Wonka takes them at its next `wonka work` call or webhook delivery.

### Estimate a milestone

Estimate it yourself; Wonka makes no model call for one. When the `wonka`
command is out of reach, say once that no estimate is possible, and go on.

1. Read the history of the repository's finished issues:
   `wonka status --history <owner>/<repo>`. It prints `workers`, the
   `[serve] workers` Wonka runs at once, and `issues`, one per finished
   issue: `outcome` (`merged` or `closed`), `size` (`S`, `M`, `L`, `XL`
   from its plan, or null), `kind` (its toolchains), `tokens` (`total` and
   `by_model`), `seconds` (`working`, Wonka's own time, and `elapsed`, from
   Wonka's start to the merge or close), `runs`, `review_rounds` and its
   times. Issues whose log `wonka clean` deleted are still listed.
2. Read the milestone's open issues with the `gh issue list` above, and
   each one's open "blocked by" issues:

   ```bash
   gh api repos/<owner>/<repo>/issues/<n>/dependencies/blocked_by --jq '.[] | select(.state == "open") | .number'
   ```

3. Give each open issue a size: its `wk-size-*` label once planned, or else
   your own guess from its text, marked as a guess.
4. For each size and kind, take the median `tokens.total` and
   `seconds.elapsed` of the merged issues like it; with fewer than five,
   use all merged issues of that size, and say so.
5. Lay the issues out at most `workers` at a time, each after its blockers,
   and add up the tokens and the time to the last merge.

Show the total tokens, the timeline the milestone should take, each issue's
size and figures, and what they were based on: how many finished issues,
and which sizes were guessed or had little history.

## 3. Steer an issue

Steer with a comment whose first line is the command, on the issue or in its
pull request's conversation, never in a comment on a file or a review
summary:

| Command | When |
| --- | --- |
| `/wonka plan [guidance]` | The plan or the pull request goes the wrong way: Wonka plans afresh with the guidance and opens a new pull request that replaces the old one |
| `/wonka apply` | Its work stopped unfinished, or the issue was cancelled, and it should go on with the same plan |
| `/wonka cancel` | Stop the work and hold the issue until a later `/wonka apply` or `/wonka plan` |

- **Approving packages** is the user's own decision. Wonka approves a list that
  passes every check itself, unless its `new_packages` setting is `ask`. When a
  status comment lists packages to approve, show the list with its reports, its
  failed checks and what accepting each means, malware first, and have the user
  write the command it ends with. Never post it for them, and never suggest
  accepting a failure.
- **Guidance** for `/wonka plan`: write it from what the user says is wrong.
  Say what to change and what to keep, in short sentences, as instructions
  to Wonka; keep the user's own constraints and file names. Put it on the
  lines after `/wonka plan`. Add nothing the user did not say.
- **Small fixes to a pull request** need no command: an ordinary review
  comment there is enough, and Wonka addresses it.
- Show the full comment and where it goes, and wait. Once approved, write it
  to a file and post it, on the issue or on the pull request's number alike:

  ```bash
  gh issue comment <n> -R <repo> --body-file <file>
  ```

- **Confirm it was read.** Wonka acts at its next run, so check later, when
  the user asks, rather than waiting here. The URL `gh` printed ends with
  `#issuecomment-<id>`; Wonka's 👍 on it means the command was read:

  ```bash
  gh api repos/<owner>/<repo>/issues/comments/<id>/reactions --jq '.[] | select(.content == "+1") | .user.login'
  ```

  A refused command gets a reply after it instead, saying why; report it.
  No reaction and no reply after a run means Wonka has not run yet, or the
  user's repository role is not one Wonka trusts to command.

## 4. Review queue

For each repository, list Wonka's open pull requests:

```bash
gh pr list -R <repo> --state open --limit 200 --json number,title,url,headRefName,isDraft,mergeable,reviewDecision,statusCheckRollup,labels,createdAt,body \
  --jq '[.[] | select(.headRefName | startswith("wonka/"))]'
```

Show one table across every repository, one row each:

- the pull request, and its issue from the `Closes #<n>` line of its body;
- its `wk-size-*` label;
- draft or ready;
- checks: failing when any `statusCheckRollup` entry has a `conclusion` of
  `FAILURE`, `CANCELLED`, `TIMED_OUT` or `ACTION_REQUIRED`, pending when any
  is still running, passing otherwise, none when the list is empty;
- mergeability (`mergeable`), and the review state (`reviewDecision`, none
  when empty);
- how long it has waited since `createdAt`, in hours or days.

Put first the ones ready for review: not draft, checks passing or none, and
mergeable. Sort each group oldest first.

## 5. Inbox

Across the repositories, list what waits for a person, in this order. To read
an issue's status comment:

```bash
gh api repos/<owner>/<repo>/issues/<n>/comments --paginate \
  --jq '.[] | select(.body | contains("<!-- wonka:status -->")) | {updated_at, body}'
```

- **Stuck**: open issues labelled `wk-stuck`
  (`gh issue list -R <repo> --label wk-stuck --state open --json number,title,url`).
  Give each the reason from its status comment: the `### Wonka:` heading,
  then the first lines under `**Refused:**`, `**For a person:**`,
  `**Packages to approve**` or
  `**Why it stopped:**`.
- **Stopped unfinished**: those stuck issues whose heading is
  `Stopped: the work did not finish`, listed apart, since a comment on the
  draft pull request or `/wonka apply` lets Wonka go on.
- **Questions**: open issues labelled `question` whose body holds
  `<!-- wonka:filed -->`, with the issue they came from, named on the line
  "Opened while working on …". To answer one, the user dictates the answer;
  show it as a comment, wait, then post it with `gh issue comment`.
- **Broken base branch**: open issues labelled `wk-base-broken`, Wonka's own
  marker issues; adding `wonka` to one hands the repair to Wonka.
- **A stopped instance**: for open issues labelled `wonka` that are not
  `wk-stuck` or `wk-cancelled`, find the newest `updated_at` among their
  status comments. When it is more than 6 hours old, or none has a status
  comment, say Wonka may have stopped in that repository. A Wonka that only
  waits for reviews leaves its comments alone too, so suggest `wonka doctor`
  or `wonka status` to check, and ask the user before using another span
  than 6 hours.

## 6. Wonka's own data

When the `wonka` command is reachable, read what it records instead of
guessing from GitHub:

| Command | Gives |
| --- | --- |
| `wonka status --json` | A JSON object: `last_pass`, when the last `wonka work` pass finished (UTC, or null), and `issues`, one object per issue in Wonka's workspace: `issue` (`<owner>/<repo>#<n>`), `status`, `pull_request`, `updated_at`, token totals, `seconds`, `runs`, `rounds`, `steps`, `criteria`; `--all` adds issues whose pull request is merged or closed |
| `wonka usage --json` | What model calls used today, in UTC: `usage`, with requests and tokens by kind per repository and day, and `today`, with each repository's `tokens`, `limit`, `left` and `resets_at`; `--by hour`, `model`, `role` or `issue` splits it and `--days <n>` adds earlier days |
| `wonka status <owner>/<repo>#<n>` | The issue's full log, as JSON: each run, its rounds and why it stopped |
| `wonka status --lessons <owner>/<repo>` | The lessons Wonka learned on the repository, from failed rounds and review comments |
| `wonka status --history <owner>/<repo>` | A JSON object: `workers`, the `[serve] workers` setting, and `issues`, one per finished issue of the repository with its `size`, `kind`, `tokens`, `seconds` and `outcome`, issues whose log was deleted included |
| `wonka doctor [<owner>/<repo>]` | Checks the setup, and with an issue or a repository, Wonka's access to that repository |

- When `wonka status --json` lists none of the open `wonka` issues that
  carry `wk-planned` or a status comment on GitHub, say the command may
  reach the wrong workspace, such as a `wonka` run outside the checkout
  whose `.env` sets `WONKA_CONFIG`, instead of reporting nothing in
  progress.
- Run only these read commands. Never start `wonka work`, `wonka serve`,
  `wonka plan`, `wonka apply` or `wonka setup`, edit Wonka's config or
  lessons, or run `wonka doctor --models`, which spends tokens, unless the
  user asks for that one command.

## 7. Report back

End every answer about Wonka's work with these two parts, after any detail
the user needs:

1. **A summary table**, one row per issue or pull request, the ones that
   wait for the user first:

   | Issue or pull request | State | Waits for | Next step |
   | --- | --- | --- | --- |

   Name each with its number and title. Put the ones that share a state and
   a cause in one row. When the answer already is a table with one row each,
   such as the review queue, do not repeat it; for a single item, write one
   sentence instead.
2. **Suggested next step**: the one action that unblocks the most work, why,
   and the command or prompt that does it. When nothing waits for the user,
   say so.

Only suggest it: a label or comment still waits for the user's approval.

## Out of reach

Do not approve, merge or close Wonka's pull requests, or change a
repository's settings, from this skill. Tell the user what to do instead:
the `review-wonka-pr` skill reviews, approves and merges them.

## Without a shell or a logged-in `gh`

Do not try other credentials. Give the user each label to add and each
comment to post as text, with the issue's URL, so they do it themselves.
