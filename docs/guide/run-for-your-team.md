# Run Wonka for your team

## Start the work

`wonka work` takes the next action on every labelled issue, so nobody has to
run a command. People only label issues, review pull requests, and comment.

| Command | Takes |
| --- | --- |
| `wonka work` | The issues one at a time |
| `wonka work --workers N` | Up to `N` issues in the same pass, so a backlog clears faster |
| `wonka work --yolo` | Without `--workers`, one issue per CPU, at most 4, and finishes them without a person in the loop: it merges every green pull request whatever its size, and ignores `max_open_pull_requests` |

Each issue at once runs its own agent, so it spends tokens faster.

## What `work` does with each issue

It takes the open issues labelled `wonka` (`[github]` `label`), oldest first
within each repository, and takes the next action on each.

First it records how each pull request it knows ended, merged or closed, once it
is no longer among the repository's open pull requests, which it lists anyway.
An issue a running step holds is left to the next call.

### New and blocked issues

- **A new issue** is planned and implemented in the same call, without a
  person reviewing the plan, so label an issue only when it is ready.
- **A blocked issue**, by the code host's "blocked by" relationship, waits
  while any of its blockers is open. Once every blocker is closed, whatever
  the reason, the next `work` call processes it normally. A failure to read
  its blockers fails only that issue.
- **A repository at its daily token budget** starts no new step for the rest
  of that UTC day, and a running step stops at its next round boundary with
  no command. The first call after midnight UTC goes on by itself.

### Runs that did not finish

- **An issue whose last run did not finish** is resumed with the same plan at
  the next call. An issue is planned once; only `/wonka plan` plans it again.
- **A run that the code host, a remote, or a model provider stopped for now**,
  after its retries, is logged as `unavailable` and is resumed at the next
  call. It does not count as a run that did not finish. After five in a row,
  the work waits for `/wonka apply`.
- **An issue whose work stopped unfinished**, because a second run in a row
  did not finish or a run published unfinished work, gets `wk-stuck`. What it
  did is pushed as a draft pull request whose description lists what is still
  unmet, and names the commit it judged:
  - From then on the conversation is on the draft: Wonka's notice goes there,
    and a person's comment on it resumes the work.
  - Until then `work` runs no implementation or review for it; bots' comments
    and CI failures do not resume it.
  - A conflict with the base branch needs no comment: `work` resolves it and
    runs the tests. When they pass, it pushes the branch; otherwise the branch
    stays as it was, and `work` tries again once it or the base branch moves.
    The draft, its unmet criteria, and `wk-stuck` stay either way.
  - A comment on a draft that conflicts gets the conflicts resolved before
    anything else. If they cannot be, Wonka says so on the draft and stops.
  - A push to its branch by a person whose role or login Wonka trusts, as for
    comments, is checked once: Wonka runs the tests and review on the new
    commit, without changing or committing anything. Bots' pushes and Wonka's
    own are not checked.
  - When everything passes, the description says every criterion is now met
    at that commit, and the draft leaves draft as `[github]` `draft` says.
    Otherwise it lists only what is still unmet, at that commit.
  - With nothing to publish, there is no draft, and `/wonka apply` on the issue
    tries again.
- **An issue whose pull request stopped bots** keeps its label; `work` says
  so once on the pull request and answers bots again once it addresses a
  person's comment or a new plan.

### When the model account is out of credit

A run the model provider refused because the account is out of credit is logged
as `out_of_credit` and ends the `work` call with an error, so the next issues do
not start. The run does not count as unfinished.

- The status comment says the work is paused, and a notice says so once per
  outage when that comment was not just posted.
- Each later `work` call, and each action of `serve`, first sends the model that
  ran out one short request. While the provider still refuses it, it prints that
  the work is paused and stops without touching GitHub or any issue, so an
  outage adds one `out_of_credit` run however long it lasts.
- The first call or action the provider answers goes on by itself, as does one
  whose config no longer runs any role on that provider.

### A new plan

`/wonka plan <guidance>` starts afresh: the new plan, told why the old one
stopped, is carried out on a new branch, and the new pull request closes the
earlier one, saying it was superseded.

A new plan with nothing to code keeps the open pull request instead:

- Under one that leaves everything to a person or finds the issue done, Wonka
  goes on with the pull request, resolving conflicts, fixing CI, and answering
  comments, and does not close the issue while it is open.
- Under one that is refused or split, Wonka does no more work on it but still
  reads its commands and links it in the status comment, and a person closes it
  or comments `/wonka plan <guidance>`.

### Plans with nothing to code

- **A split plan** has its pieces filed as sub-issues, which Wonka works on
  under the issue's label, as
  [Issues that need several pull requests](plan-an-issue.md#issues-that-need-several-pull-requests)
  says; the issue closes once all of them are closed.
- **A refused issue** gets `wk-stuck` and waits for `/wonka plan <guidance>`.
- **A plan only a person can carry out** gets `wk-stuck` and what to do by
  hand in its status comment, with a notice when that comment was edited, and
  `work` spends nothing on it until a person acts on it. `/wonka apply` is
  refused too.

### Pause an issue

Comment `/wonka cancel`, or take the issue's label off. Add the label back to
resume at the next `work` call or webhook delivery.

Removing the label stops the issue's next step from starting, whether a webhook
queued it or `work` listed it, and Wonka prints that it skipped the issue. It
does not stop an `apply` that is already running.

### When an issue fails

One failed issue does not stop the others, and neither does a repository whose
issues cannot be listed; `work` exits 1 if any failed. When no repository has
a labelled issue, it says so once and exits 0.

When GitHub stays unavailable after the retries, the pass stops early instead of
failing every issue, prints why, and exits 1; the next pass starts again. It stops
at once when a repository cannot be listed, and otherwise after two issues in a row
failed that way. Issues already running beside them finish first.

## The status comment

On each issue it takes, `work` keeps one comment up to date, which it edits in
place:

- the issue's status;
- the reason the plan refuses the issue, if it does; nothing else of the
  plan is shown;
- the sub-issues a split's pieces were filed as, each with its repository,
  state, and pull request, or the pieces of an older split;
- what to do by hand, when the plan leaves everything to a person;
- the pull request, once one is open;
- the issues opened for later while working on it;
- the packages that wait for your approval, if any;
- why the last run stopped, when it did not finish, collapsed when the output
  is long;
- the command to run next.

Editing a comment notifies no one. So when you have to act, Wonka also posts a
short new comment saying so and linking to the status comment, once each time:

- a run that did not finish;
- a refused issue;
- an older split Wonka cannot file;
- a plan only a person can carry out;
- packages to approve;
- a failure, such as a failing baseline.

A status comment posted new notifies by itself, so it gets no such comment.

## Status labels

Wonka also labels each issue it takes, so the issue list shows where each
one stands:

| Label | On the issue while |
| --- | --- |
| `wk-planned` | It has a plan, through every run and retry, and while its pull request is open |
| `wk-size-S`, `wk-size-M`, `wk-size-L`, `wk-size-XL` | Its pull request's change measures that size, as [How a change is measured](pull-requests.md#how-a-change-is-measured) explains; before there is one, its plan's `## Category` gives it. Each new commit or plan may swap it |
| `wk-stuck` | It waits for a person to read the status comment: its plan refuses it, splits it in an older form Wonka cannot file, or leaves everything to a person; its plan needs packages that are not approved; its work stopped unfinished; or Wonka could not go on |
| `wk-base-broken` | Wonka's own marker issue says the base branch's latest commit has a failed check; your issues never carry it |
| `wk-cancelled` | It is held by `/wonka cancel`, until `/wonka apply` or `/wonka plan` |

- `wk-stuck` and `wk-cancelled` come off once Wonka works on the issue again.
  A refused issue, a split, or a plan only a person can carry out has nothing
  for Wonka to code, so it is never `wk-planned`.
- `wk-base-broken` is on a marker issue of its own, not on one of yours. Add
  `wonka` to it to hand the repair to Wonka, fix the failing check by hand, or
  close the marker issue. Wonka comments on it when the base branch still
  fails, and comments on and closes it once the branch is green again, unless
  it carries `wonka`.
- GitHub creates each label the first time Wonka puts it on.
- A label you take off stays off until it would come off and be put on again.
- `[github]` `status_label_prefix` sets the `wk-` prefix; `""` puts no
  labels on, and takes off the ones Wonka put on.

## Commands

Steer an issue with commands, written as the first line of a comment on the
issue or in its pull request's conversation:

| Command | Effect |
| --- | --- |
| `/wonka apply` | Has Wonka try the plan again after its work stopped unfinished, addressing new review comments too, or go on after `/wonka cancel` |
| `/wonka plan [guidance]` | Plans the issue afresh, taking the rest of the comment as guidance, and implements the new plan on a new branch; its pull request closes the earlier one. A new plan with nothing to code keeps the open pull request |
| `/wonka allow [name...]` | Approves exactly the packages the status comment lists, while it asks for that, and accepts the failed checks and reports named; see [Approving packages](approving-packages.md) |
| `/wonka cancel` | Removes queued work, ends a running apply at a round boundary, and holds the issue until a later `/wonka apply` or `/wonka plan` |
| `/wonka help` | Replies with the list of commands |

### How commands are handled

- **Who may command.** Only the repository roles in `[github]`
  `trusted_associations`; logins trusted only through `trusted_logins`, such
  as review bots, cannot.
- **Acknowledgement.** Wonka reacts with a 👍 to each command, and once to
  each comment by a trusted author that @mentions its account, on the issue
  or in its pull request; a review summary cannot take a reaction. The
  reaction only shows the comment was read and changes nothing Wonka does.
- **Refusals.** Wonka posts no reply when it carries out a command; when it
  refuses one, it replies saying why.
- **When.** Commands are handled at the next `work` call or webhook delivery;
  a running apply also checks for cancellation.
- **Where.** A `/wonka` line in a comment on a file or in a review summary is
  not acted on; Wonka replies once in the conversation that commands go there.
- **Edits.** Wonka reads a command as it stands when it handles it. An edit
  to a command Wonka already carried out or refused is ignored: Wonka replies
  once that a new comment is needed, and stays silent on later edits.
- **After `/wonka plan` on a pull request.** Until the new plan opens its
  own pull request, which closes the earlier one, Wonka keeps reading
  commands on the earlier pull request while it is open, and posts there
  the notices that ask a person to act, such as work that failed.
- **Order.** A `/wonka cancel` refuses the `/wonka plan`, `/wonka apply`, and
  `/wonka allow` comments written before it that Wonka has not acted on yet.

## Cancelling

Cancellation lets the current round finish, then stops before another round,
commit, or push, even when that round passes.

- Implementation changes stay in the clone.
- An interrupted conflict resolution is aborted.
- An unfinished refactor is discarded when the next run starts.
- `wonka apply` run by hand notices a cancel too, while the hold applies only
  to `work` and `serve`.

## Which repositories

`wonka work` takes, in this order of preference:

1. the repository you give it: `wonka work <owner>/<repository>`;
2. the repositories `[github]` `repositories` lists, in that order;
3. every repository of `[github]` `org` that your account can see, found with
   one issue search and taken by name.

With none of them, it exits 1 and names both settings.

## Limit open pull requests

`work` keeps at most `[github]` `max_open_pull_requests` of Wonka's pull
requests open in each repository it changes, draft or ready.

- At the limit, an issue without an open pull request is neither planned nor
  implemented, and `work` prints `Waiting:` for it.
- Issues whose pull request is open still get their comments, CI failures, and
  conflicts handled, since finishing them is what frees a place.
- `apply` ignores the limit.

## Code in other repositories

Issues can live in one repository, such as a team tracker, and change
others. List the repositories they may change in `[github]`
`code_repositories`:

```toml
[github]
repositories = ["acme/tracker"]                       # where the issues are
code_repositories = ["acme/widgets", "acme/gadgets"]  # what they change
```

### Which repository an issue changes

The repositories an issue may change are chosen the first time Wonka takes it:

1. the ones its labels `wonka:<owner>/<repository>` name, such as
   `wonka:acme/widgets` (the prefix is `[github]` `label`);
2. without such a label, every repository listed.

An issue whose label names a repository the list leaves out is not started:
`work` prints why and tries again at its next run. Create the labels on the
repositories the issues are in, such as
`gh label create wonka:acme/widgets --repo acme/tracker`.

With one candidate, the issue changes it. With several, the planning agent reads
a clone of each and decides:

- A plan for one pull request names its repository under `## Repository`, and
  the issue changes that one.
- An issue that needs changes in several ends in a `## Split`, with one piece
  per pull request and repository, which Wonka files as sub-issues in the
  issue's repository.

Once a run has started, the repository stays, even if the labels change.

### What happens where

- **On the issue:** the plan, the status comment, notices, and `/wonka`
  commands, as for any issue.
- **In the repository changed:** the clone, the branch
  `wonka/<owner>/<repository>/<number>-…` named after the issue's repository,
  the pull request, its CI checks, and the lessons.
- The pull request names the issue as `acme/tracker#42`, in its title and in
  its `Closes` line.
- Wonka's GitHub login or App needs access to both repositories, and `wonka
  serve` needs the webhook on both. Run `wonka doctor <owner>/<repository>`
  for each.

### Branches of a split

- Each sub-issue's branch is named after the parent,
  `wonka/<parent owner>/<parent repository>/<parent number>-<slug>`, with the
  parent's title as the slug, so the branches of one split share a name in
  every repository.
- Pieces that go to the same repository carry their number in the `## Split`'s
  order: `42-1-<slug>`, `42-2-<slug>`, … A repository with one piece gets no
  number.
- A sub-issue's pull request says `Closes <sub-issue>` and `Part of <parent>`,
  never closing the parent, and lists the pull requests the other pieces
  already have.
