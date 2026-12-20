# Security policy

## 1. Reporting a vulnerability

Report a vulnerability privately through GitHub's private vulnerability
reporting: on the repository's **Security** tab, choose **Report a
vulnerability**. Only the maintainers can read the report. Do not open a public
issue, pull request, or discussion about it.

Include what an attacker can do, the steps to reproduce it, and the Wonka
version (`wonka --version`). Use synthetic files and test accounts; never send
real credentials or tokens. The maintainers aim to answer within a week, and
credit you in the release notes when the fix is released unless you ask not to be.

## 2. Supported versions

Only the latest release on PyPI (`wonka-factory`) gets security fixes. Wonka is
in alpha, so a fix ships in a new release rather than as a backport to an older
one.

## 3. Data handling

Wonka keeps on its own host the clones of the repositories it works on, and in
its database each issue's log and plan and the lessons it learned. By default
it deletes an issue's clone when the issue finishes, and its records 30 days
later; `record_days = 0` and `lessons = false` in `[retention]` keep nothing
once an issue finishes. The user guide's **Data Wonka keeps** section lists
each kind of data and when it goes. What the model providers keep depends on
the operator's agreement with each one.

## 4. Scope

In scope is anything that lets someone make Wonka act beyond what the user
guide's safety rules allow, such as:

- **Prompt injection through issue text,** comments, review threads, commit
  messages, repository files, or a failed check's log, that leads an agent to
  break a rule Wonka enforces: reading or writing outside the issue's clone,
  editing protected paths such as `.github/workflows`, running commands its
  tools do not permit, or leaking secrets into a pull request, comment, or log.
- **The agent skills in `skills/`,** and the script that installs them, when
  following a skill makes an agent run something the user did not approve.
- **The sandbox:** repository code, installs, or tests that reach host files,
  credentials, or the network beyond what the sandbox allows.
- **Webhooks and GitHub access:** a delivery or comment that makes `serve` act
  for someone outside `trusted_associations` or `trusted_logins`, or a way to
  obtain the GitHub App key or a token.

Out of scope:

- A model that writes poor code, or that a hostile issue talks into a change
  that a reviewer would then have to accept: Wonka opens pull requests for
  people to review and never trusts the model alone.
- Spending: Wonka has no spending limit of its own, as the user guide says.
- Problems in the model providers, GitHub, or Podman themselves; report those
  to their projects.
- Repositories or issues you label for Wonka yourself, against the user guide's
  safety rules.

The user guide's **Safety** section lists the rules a safe installation follows,
and `docs/ARCHITECTURE.md` describes the security boundaries.
