---
name: review-wonka-pr
description: Review one pull request Wonka opened against its issue's acceptance criteria, then approve it, request changes, have Wonka replan it, or squash-merge it, using gh with the user's own login. Use when the user wants to review, check, approve, request changes on, replan or merge a Wonka pull request, or asks for the next one in Wonka's review queue.
license: Apache-2.0
metadata:
  source: https://github.com/moises-querol/wonka
---

# Review Wonka's pull requests

Review one of Wonka's pull requests for the user, with the GitHub CLI (`gh`)
and their own login: summarize it against its issue's acceptance criteria,
flag what does not fit, and act on it. Never use other credentials.

Reading is free. Posting is not: show the exact review, comment or merge and
wait for the user's approval before each one, because every post reaches
Wonka and notifies the people watching the pull request.

## 1. Find what to work with

- **Repository**: the one the user names, as `<owner>/<repo>`, or the one in
  the pull request's URL. Without either, take it from
  `git remote get-url origin`, or ask.
- **Wonka's pull requests**: their head branch starts with `wonka/`
  (`[github]` `branch_prefix`). Review no other pull request: say it is not
  Wonka's and stop.
- **Labels**: status labels start with `wk-` unless the team changed
  `[github]` `status_label_prefix`; check with
  `gh label list -R <repo> --limit 200 --json name --jq '.[].name'`.
- **The `wonka` command**: use the command the user set in `WONKA_COMMAND`,
  such as `cd ~/wonka && uv run wonka` or `ssh wonka-host wonka`. When it is
  unset, use `wonka` if `command -v wonka` finds it. Below, `wonka
  <subcommand>` means that command. With neither, work from `gh` alone.

## 2. Pick the pull request

The user gives a URL or a number. For "the next one", list Wonka's open pull
requests and take the oldest that is ready for review: not a draft, no
failing or pending check, and mergeable.

```bash
gh pr list -R <repo> --state open --limit 200 --json number,title,url,headRefName,isDraft,mergeable,statusCheckRollup,createdAt \
  --jq '[.[] | select(.headRefName | startswith("wonka/"))] | sort_by(.createdAt)'
```

Read the one chosen:

```bash
gh pr view <n> -R <repo> --json number,title,url,author,headRefName,headRefOid,baseRefName,isDraft,mergeable,mergeStateStatus,reviewDecision,statusCheckRollup,files,body
```

## 3. Read what the pull request carries

- **Issue**: the `Closes #<n>` line of the body. Read it with
  `gh issue view <n> -R <repo> --json number,title,body,labels,url`; its
  `wk-size-*` label is the size Wonka measured.
- **Checks**: `statusCheckRollup` holds check runs, which carry `status`
  and `conclusion`, and commit statuses, which carry `state`. Failing when a
  check run's `conclusion` is `FAILURE`, `CANCELLED`, `TIMED_OUT` or
  `ACTION_REQUIRED`, or a status's `state` is `FAILURE` or `ERROR`; pending
  when a check run's `status` is not `COMPLETED` or a status's `state` is
  `PENDING` or `EXPECTED`; passing otherwise; none when the list is empty.
- **Mergeability**: `mergeable` is `MERGEABLE`, `CONFLICTING`, or `UNKNOWN`
  while GitHub still computes it; `mergeStateStatus` `BLOCKED` means a branch
  protection rule holds it.
- **Unmet**: the part of the body between `<!-- wonka:unfinished -->` and
  `<!-- /wonka:unfinished -->`. It opens with **Unfinished.** and lists what
  is still unmet, or with **Finished.** when nothing is.
- **Steps for a person**: the body's `## For a person` section, up to the
  next heading; each list item is one step left to a person.
- **Diff**: `gh pr diff <n> -R <repo>`. Write it to a file and read it in
  parts when it is long. Do not check out the branch or run its tests: the
  review reads the diff and the checks GitHub reports.

## 4. Take the acceptance criteria

- **From Wonka's plan**, when the `wonka` command is reachable. The plan
  holds the criteria Wonka worked to, amended by people's comments, and its
  latest review judged each:

  ```bash
  wonka status <owner>/<repo>#<n> | jq '[.runs[]?.rounds[]? | .review? | select(. != null)] | last | .criteria[]? | {criterion: .criterion, met: .met, evidence: .evidence}'
  ```

  Without `jq`, read the same fields from the JSON with `python3`.
- **From the issue body** otherwise, or when the log has no review yet or
  says Wonka never took the issue: the items under its
  `## Acceptance criteria` heading.
- Say which source you used, in the summary's first lines.
- Wonka's own `met` and `evidence` are its judgement. Judge each criterion
  again from the diff, and say where you disagree.

## 5. Summarize and flag

Show the summary in this order:

1. The pull request and its issue, with both URLs, the size label, draft or
   ready, checks, mergeability and review state (`reviewDecision`).
2. Where the criteria came from: Wonka's plan or the issue body.
3. The criteria as a table, one row each, unmet ones first. The evidence is
   the files and diff hunks that address the criterion, as `path:line`, or
   **none**:

   | Criterion | Met | Evidence |
   | --- | --- | --- |

4. What the unfinished notice lists as unmet, or that it says finished.
5. The `## For a person` steps, or that there are none.
6. **Flags**:
   - changes no criterion asks for, file by file; tests for a criterion and a
     lock file that follows a dependency change count as asked for;
   - criteria with no change behind them;
   - changed files outside the scope the issue names, such as files or
     modules it lists as out of scope.

End with a **Suggested next step**: approve, request changes, replan or
merge, and why. Only suggest it, and wait for the user's word.

## 6. Act on the user's word

Write each text to a file, show it in full with where it goes, and wait.

- **Who opened it.** When `author.login` equals `gh api user --jq .login`,
  Wonka runs with the user's own login, and GitHub lets no author approve or
  request changes on their own pull request. Say so instead of trying, and
  offer a comment review (`--comment`) for change requests. The user guide's
  "Give Wonka its own identity" sets up an account of Wonka's own.
- **Approve**:

  ```bash
  gh pr review <n> -R <repo> --approve --body-file <file>
  ```

- **Request changes** with the review comments the user dictates, as one
  review, so Wonka follows up on each. Put each comment on the line it is
  about, on the head commit:

  ```bash
  gh api repos/<owner>/<repo>/pulls/<n>/reviews --method POST --input <review.json>
  ```

  where `<review.json>` holds
  `{"commit_id": "<headRefOid>", "event": "REQUEST_CHANGES", "body": "<summary>", "comments": [{"path": "<file>", "line": <line>, "side": "RIGHT", "body": "<comment>"}]}`.
  Use the user's words; add nothing they did not say.
- **Replan** when the work goes the wrong way: `/wonka plan <guidance>` as
  a comment in the pull request's conversation, never in a review summary or
  a comment on a file. Write the guidance from what the user says is wrong,
  as short instructions to Wonka: what to change and what to keep. Wonka
  opens a new pull request that replaces this one.

  ```bash
  gh pr comment <n> -R <repo> --body-file <file>
  ```

- **Whose comments count.** Wonka's follow-up reads reviews and comments only
  from the repository roles in `[github]` `trusted_associations`, the owners,
  members and collaborators by default. When the user's role is not one of
  them, say Wonka will ignore what they post.

Report the URL `gh` prints and the suggested next step, such as merging once
it is approved. Wonka acts at its next run; do not wait for it.

## 7. Merge

Merge one pull request per approval. Read it again with `gh pr view` right
before, and refuse when any condition fails, naming each one that does:

- it is a draft;
- a check failed;
- a check is still pending. With no checks reported, treat it as pending when
  the base branch holds `.github/workflows`, since CI has not started;
  otherwise say there are none and merge only if the user confirms;
- GitHub reports it not mergeable: `mergeable` is not `MERGEABLE`, or
  `mergeStateStatus` is `BLOCKED`;
- a reviewer's latest review asks for changes;
- a `## For a person` step the user has not confirmed: list each step and ask
  whether it is done.

When every condition holds, find whether the base branch requires a merge
queue:

```bash
gh api graphql -F owner=<owner> -F name=<repo> -F branch=<baseRefName> \
  -f query='query($owner: String!, $name: String!, $branch: String!) { repository(owner: $owner, name: $name) { mergeQueue(branch: $branch) { id } } }'
```

Show the command and wait. Without a queue (`mergeQueue` is null),
squash-merge it, only at the commit you reviewed:

```bash
gh pr merge <n> -R <repo> --squash --match-head-commit <headRefOid>
```

With a queue, leave out `--squash`: the same command adds the pull request to
the queue, which merges it with its own method. Say it is queued, not merged.

Never bypass branch protection or the queue, and never turn on auto-merge.
When GitHub refuses the merge, report its message and stop. The `Closes`
line closes the issue once it merges.

## Out of reach

Do not review pull requests Wonka did not open, change Wonka's settings such
as `[github]` `auto_merge`, check out the branch or run its tests, or merge
several pull requests in one approval. Through the `wonka` command, run only
`status <owner>/<repo>#<n>`.

## Without a shell or a logged-in `gh`

Do not try other credentials. Give the user the summary you can make from
what they paste, and each review or comment as text with the pull request's
URL, so they post it themselves.
