# 0044: Deploy from GitHub's main without a password

Date: 2026-12-21 · Status: accepted. Changes the `CLAUDE.md` working note that privileged steps are run by the
human: with this, a deploy of `main` is not one.

## Context
Every change to trellis reaches the host through `sudo ./install.sh`, which asks the operator's password. The
operator wants a Claude Code session on the host, and through Tendril (ADR 0039) trellis's own agents, to carry a
change from a pull request to the host without waiting for them. Whoever can run `install.sh` with chosen files
is root, so the files must not be chosen by the caller.

Agents already merge: `pi-lead` holds `git: {trellis: merge}` (ADR 0032), as the GitHub App. GitHub's ruleset on
`main` requires a pull request and the check `tests`.

## Decision
- `trellis-deploy` (`host/trellis-deploy`), installed to `/usr/local/sbin` by `install.sh` only when the site has
  `/etc/trellis/deploy.env`. A sudoers rule lets the operator run it as root without a password, with no arguments,
  `--check`, or `add-repo <name>` only.
- It fetches `main` from GitHub into its own root-owned clone (`/var/lib/trellis-deploy/src`) and installs that
  commit with `install.sh --site /etc/trellis`, then `trellis reload`. It never reads a working tree.
- It refuses unless:
  - `main` contains the commit last deployed (`/var/lib/trellis-deploy/deployed`, first written by the operator);
  - every commit on `main`'s first-parent line since then is the merge commit of a pull request merged by one of
    `APPROVERS` (GitHub logins, in `deploy.env`). The App is not one, so an agent's merge waits for the operator;
  - the check `CHECK` (`tests`) passed on the commit it deploys.
- `add-repo <name>` maps `<name>` to `<owner>/<name>` in `GITHUB_REPOS` (`/etc/trellis/site.env`), with the owner
  every mapped repo already has, then deploys. No other site value can be changed this way: subnets, users and
  `TENDRIL_USER` change the firewall or sudoers, and stay the operator's.
- Tendril's sprouts get their own profile, `sprout`: pi-claude's agent with `git: {trellis: push}` and
  `grants.tendril`. A grant on `pi-claude` would stop `pi-lead`, which has no Tendril grant, from dominating what it
  spawns. `gardener` and the `tendril` principal hold `git: {trellis: push}` to dominate it.

## Consequences
- Anyone acting as an approver's GitHub account can get code run as root by merging it, which includes a Claude Code
  session using the operator's `gh` login. The safeguard is that the code is on GitHub's `main`, passed `tests`, and
  is in the history; not that a person read it. Stricter, later: a CODEOWNERS rule requiring the operator's review on
  `install.sh`, `host/`, `bin/` and `lib/`, with Claude's pull requests opened by another account, so that the
  operator's approval is a separate act.
- GitHub's API is read without a token, 60 requests an hour: about two a commit. `TODO`: a private repo needs a
  token; read it from `/etc/trellis/secrets/` if that day comes.
- A deploy changes images only through `install.sh`; a profile or image change for a running agent still needs
  `trellis recreate`.
- `TODO`: verify on the host: the sudoers rule's empty-argument and regex forms with this sudo, and a first deploy.
