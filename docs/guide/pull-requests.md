# Pull requests

`wonka apply <issue>` carries out the issue's plan. The pull request opens once the
tests pass and every acceptance criterion is met. A cleanup of the code that
keeps everything passing follows as a second commit.

Different issues can run at the same time, each in its own terminal.

## Branches

### The branches Wonka owns

- Branches under `[github]` `branch_prefix` (`wonka/`) are Wonka's: it
  rebases and force-pushes them, so keep no other work there. It never
  touches other branches.
- The remote branch is the source of truth. You may push, amend, or
  force-push a Wonka branch, and the next run goes on from what you pushed,
  dropping whatever only Wonka's clone held.

### The base branch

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

### Closing the issue

GitHub closes an issue through the pull request's `Closes` line only when the
pull request merges into the default branch. Whatever the base branch, Wonka
closes an issue the merge left open the next time it looks at it, and only once,
so an issue you reopen stays open.

## Drafts

`[github]` `draft` decides when a pull request is a draft:

| Value | Pull request |
| --- | --- |
| `until-green` (default) | Stays a draft until its latest commit is green, as [When a commit is green](#when-a-commit-is-green) explains; a later call then marks it ready for review, which is when GitHub notifies reviewers. A new run on a ready pull request turns it back into a draft until its new commit is green |
| `always` | Always a draft |
| `never` | Opens ready |

- Once a person changes the draft state, Wonka leaves it alone, and an idle
  call says so for a green draft.
- A change GitHub applied while answering Wonka with an error, such as an HTTP
  502, is still Wonka's.
- Work that stalled unfinished is a draft until it is finished.

## Squashing

The first time Wonka marks a draft ready, it squashes the branch into one
commit titled like the pull request and force-pushes it. Commits that follow
review stay separate on top, so reviewers see what changed since they looked.

- A branch holding someone else's commit is not squashed.
- Set `[github]` `squash = false` to keep every commit.

## Merging small pull requests

### Choose what Wonka merges

`[github]` `auto_merge` lets Wonka squash-merge its own small pull requests
instead of leaving every one to a person. It names the largest size Wonka
merges:

| Value | Merges |
| --- | --- |
| `never` (default) | None |
| `S`, `M` | Pull requests that [measure](#how-a-change-is-measured) at most that size |
| `yolo` | Pull requests of any size, even when the plan leaves steps `## For a person`. For `work` it is the same as `wonka work --yolo`; `serve` changes only what it merges |

It needs `[github]` `draft` to be `until-green`, the default. With `always` or
`never`, Wonka merges nothing and does not warn you, except that `work` with
`yolo` exits 1.

Wonka merges on the call after it marks the pull request ready, when its latest
commit is green and its change measures a size no larger than `auto_merge`.

### How a change is measured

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

### When a commit is green

A commit is green when every check and commit status on it passed, apart from
`skip_checks`.

- A commit status counts as a check under its context, so a failed one holds the
  merge like a failed check, and `skip_checks` matches status contexts as it
  matches check names.
- A commit whose checks are all named in `skip_checks` counts as green.
- A status check the base branch requires, through branch protection or a
  ruleset, counts as still running until a check run or commit status of its
  name reports on the commit. Until then the pull request is neither marked
  ready nor merged, and the issue's status comment names the check.
  - A required check limited to one GitHub App counts from that App's check
    run, or from a commit status an App posted. GitHub does not tell Wonka
    which App posted a status, but checks it itself before a merge.
  - `skip_checks` applies to required checks too.
  - A private repository whose GitHub plan offers no rulesets requires only
    what its branch protection names, if any.
  - A commit with no checks yet waits for its required ones, instead of being
    judged by its last run.
  - When Wonka may not read the required checks, it judges only the checks that
    reported, and `wonka doctor` warns about it. When the code host is
    unavailable or limits its requests, the pull request waits for a later run
    instead.

### When GitHub never starts a job

GitHub can refuse to start an Actions job, for example after a failed payment or
at a spending limit. It reports the job as failed, with no steps. No change to
the code can fix that, so Wonka treats the job as blocked, not failed:

- It starts no run for the job. When other checks failed too, it works only on
  those.
- `wonka apply` says the issue waits for a person, and names each blocked job
  with the reason GitHub gives.
- The pull request is neither marked ready nor merged.
- Once the cause is gone, re-run the jobs. Their results are judged as usual,
  even on the same commit.

A job whose details Wonka cannot read is handled as a failed check.

### When a commit has no checks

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

### When the base branch is broken

Wonka also holds the merge while the base branch's latest commit has a failed
check, or while it cannot read those checks, and tries again on a later call
once the branch is green. A check named in `skip_checks` does not count.

Since that holds every pull request, the one that repairs the branch waits for a
person to merge it.

### What is left to a person

Wonka leaves the pull request open, for a person, when:

- the plan has a `## For a person` section, since something is left to do;
- the change measures larger than `auto_merge`;
- a person changed the draft state;
- a reviewer's latest review asks for changes;
- the branch holds a commit Wonka did not write.

A merge GitHub refuses, such as one a branch protection rule blocks or one
whose branch moved since its checks passed, leaves the pull request open and
ends the command successfully; Wonka does not try that merge again.

### Through a merge queue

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
