# GitHub access

This page gives the GitHub details Wonka needs today.

## Tokens

A token needs:

- **Issues read and write,** for `work`'s status comment, notices, and replies,
  and for the sub-issues and blocked-by links of a split. A user's token also
  needs at least the triage role for those links.
- **Commit statuses read.** Without it, Wonka treats the CI results as
  unreadable.
- **Contents and Metadata read,** which the access above includes, to read the
  checks the base branch requires from the branch and its rulesets. Neither
  needs admin rights.

A fine-grained token works except for CI checks, which it cannot read: Wonka
then skips fixing failed checks and, under `until-green`, leaves the pull
request a draft.

## Commit identity

- Commits are authored as `wonka[bot]`, and pull requests and replies are
  signed `— wonka[bot]`.
- GitHub still shows the token's owner as the one who pushed and commented,
  and will not let that person approve the pull requests. So a team should not
  use a developer's token: use a machine user's, or give Wonka its own identity.
- Commits use `wonka-bot@noreply.invalid`; set `[github]`
  `commit_email_domain` when a ruleset requires your domain.

## Give Wonka its own identity

A GitHub App gives Wonka its own account, whose pull requests you review and
approve like anyone's.

1. Create it under **Settings → Developer settings → GitHub Apps → New GitHub
   App** (the organization's settings for an organization), with **Only on
   this account**.
   - Turn **Webhook** off, unless `wonka serve` receives the App's
     deliveries; then set it as [Act on webhooks](host-wonka.md#act-on-webhooks) says.
   - Grant repository permissions: Contents, Issues, and Pull requests read
     and write; Checks, Actions, and Commit statuses read. Add Workflows read
     and write only if GitHub refuses a push that brings in workflow changes.
2. Note the **App ID** and generate a private key. Keep the `.pem` outside any
   repository, such as `~/.wonka/app.pem`, with `chmod 600`.
3. Install the App on the repositories Wonka works on.
4. Set both in the config file:

   ```toml
   [github]
   app_id = 123456
   app_key_file = "~/.wonka/app.pem"
   ```

Then:

- Every request, clone, and push uses a short-lived token of that
  installation, limited to the one repository; `GH_TOKEN` is not used.
- Commits are authored as `<app-slug>[bot]`, and posts are signed with it.
- A wrong ID or key, or a repository without the App, stops the command before
  anything is cloned.

To require a review, add a branch ruleset on the base branch with **Require a
pull request before merging** and one approval.

## GitHub Enterprise

Set `[github]` `url` to the host's web address:

| Host | Example |
| --- | --- |
| GitHub Enterprise Server | `https://github.acme.com` |
| GitHub Enterprise Cloud with data residency | `https://acme.ghe.com` |

- Issue URLs must then be on that host, and one install works with that host
  only.
- Sign in with `gh auth login --hostname github.acme.com`, or set
  `GH_ENTERPRISE_TOKEN` in `.env`; `GH_TOKEN` is for github.com only.
- Once `url` is set, `wonka setup` checks and offers the login for that host,
  and creates labels there.
- A GitHub App works the same way there: create and install it on the
  Enterprise host, as above, and set `app_id` and `app_key_file`. Its commits
  use that host's noreply address.
