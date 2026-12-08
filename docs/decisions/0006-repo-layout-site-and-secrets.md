# 0006: One generic repo; site config, secrets and state live elsewhere

Date: 2026-12-08 · Status: accepted

## Decision
- `agentplane` repo (private on GitHub to start): installer, agentctl, templates, image, profiles, tests, docs.
- Site config (Telegram ID, agents, subnets): a separate private `agentplane-site` repo, or local only. Passed to `install.sh --site`.
- Secrets: only in `/etc/agentplane/secrets/` on the host, with copies in a password manager. Never in git, images or backups. (sops+age is an option later.)
- State: `/var/lib/agentplane`, backed up by `agentctl backup`.
- Every version and checksum is pinned in `versions.env`. Updates are reviewed PRs.
- Plain idempotent bash installer with `--check`. Ansible only if this grows to multiple hosts.
- Reinstalls are tested in a throwaway LXD VM on this host.

## Consequences
Reinstall = clone + site config + secrets + `install.sh` + `agentctl restore`.
