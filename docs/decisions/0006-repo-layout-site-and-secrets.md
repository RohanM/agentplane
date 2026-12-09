# 0006: One generic repo; site config, secrets and state live elsewhere

Date: 2026-12-08 · Status: accepted

## Decision
- `agentplane` repo (private on GitHub to start): installer, agentctl, templates, image, profiles, tests, docs.
- Site config (Telegram ID, agents, subnets; no secrets): by default `site/site.env` in the clone, gitignored, which `install.sh` reads unless `--site DIR` points elsewhere (e.g. a separate private repo, if you want it versioned). The installed copy lives in `/etc/agentplane/site.env` and is included in `agentctl backup`. (Updated 2026-12-09; was "separate repo or local".)
- Secrets: only in `/etc/agentplane/secrets/` on the host, with copies in a password manager. Never in git, images or backups. (sops+age is an option later.)
- State: `/var/lib/agentplane`, backed up by `agentctl backup`.
- Every version and checksum is pinned in `versions.env`. Updates are reviewed PRs.
- Plain idempotent bash installer with `--check`. Ansible only if this grows to multiple hosts.
- Reinstalls are tested in a throwaway LXD VM on this host.

## Consequences
Reinstall = clone + site config + secrets + `install.sh` + `agentctl restore`.
