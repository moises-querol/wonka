# Follow up on a pull request

Wonka does not stay running. Each call of `apply` looks at what changed and
acts on it, and `work` makes those calls for you.

## What each call does

Run the same command again whenever something changed:

| Situation | What happens |
| --- | --- |
| Nothing changed | Prints the pull request URL |
| Every check passed on Wonka's commit | Marks the draft ready for review, and merges it when `auto_merge` allows |
| No checks ran on Wonka's commit | Goes by the run's log, as [When a commit has no checks](pull-requests.md#when-a-commit-has-no-checks) explains, and prints the condition that blocks it |
| New or edited comments | Amends the plan's criteria when a person's comment overrules them, addresses those that ask for something, pushes, replies once in each file comment thread and once in the conversation for the rest, and resolves threads as `resolve_threads` allows |
| CI checks failed on Wonka's commit | Fixes them from the checks' output and pushes, once per commit |
| CI checks still running | Names them and does nothing |
| GitHub never started a CI job | Names it with GitHub's reason and starts no run for it, as [When GitHub never starts a job](pull-requests.md#when-github-never-starts-a-job) explains |
| The base branch conflicts with the branch | Resolves the conflicts, tests the result, reviews what the update changed, fixes it only if either fails, and force-pushes |
| The base branch conflicts with work that stopped unfinished | Resolves the conflicts and runs the tests; force-pushes when they pass, and otherwise leaves the branch as it was; the draft and its unmet criteria stay either way, as [Runs that did not finish](run-for-your-team.md#runs-that-did-not-finish) says |
| You edited the plan with `wonka plan --edit` | Applies the plan again on top of the existing work |
| The pull request waits in the merge queue | Prints that it waits, and does nothing |
| The merge queue took the pull request out | Prints why, then fixes and requeues it, as [Through a merge queue](pull-requests.md#through-a-merge-queue) explains |
| The pull request is merged | Closes the issue if it is still open, prints the merged status and URL, and stops successfully |
| The pull request was closed without merging | Says how to recover, as the FAQ shows, and stops successfully |

## Comments that change the plan

The review judges the work against the plan's acceptance criteria, so a comment
that overrules one would otherwise fail work that does what the comment asked.
Before a run, one model call reads what people wrote and may amend the plan.

### What can amend a plan

- **Comments** of people with a role in `[github]` `trusted_associations` may
  waive, reword, or add criteria. Bots and logins trusted only through
  `trusted_logins` cannot amend a plan.
- **An edit to the issue** after it was planned may waive or reword a criterion
  the issue no longer asks for, only when the issue's author has a trusted role.

To undo a change, edit the plan, which applies it again, or leave another
comment.

### What happens to an amended plan

- The plan keeps every change under `## Amended criteria`, and the pull request
  gets a comment listing them.
- Wonka does not merge a pull request whose plan was amended, whatever
  `auto_merge` says. Merge it yourself once you have read the changes.
- Comments that would waive more than half of the criteria, or leave none, change
  nothing: the pull request gets a comment suggesting `/wonka plan <guidance>`, and
  the run goes on with the plan as it was.

### What comments cannot change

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

## Keeping up with the base branch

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

## Whose comments count

### Trusted authors

Wonka reads comments from the repository's owners, members, and collaborators.

- `[github]` `trusted_associations` narrows that, for example to
  `["OWNER", "MEMBER"]`.
- `[github]` `trusted_logins` adds accounts whatever their role, such as a
  review bot: `trusted_logins = ["coderabbitai[bot]"]`.
- Lessons are learned only from people's comments.

### Mentions and questions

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

### Comments from bots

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

## Review threads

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

## Issues for later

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
