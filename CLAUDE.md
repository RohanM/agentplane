# CLAUDE.md

Infrastructure-as-code for a single-host agent plane. Read `README.md`, then `docs/architecture.md` and `docs/decisions/`.

## Invariants (do not break without a new ADR)

- No real secrets in this repo or in agent images or containers. Secrets live only in `/etc/agentplane/secrets/` and are mounted into the gateway alone.
- No Anthropic API key. The operator's Claude subscription token (`claude setup-token`) is added by the gateway only on its Anthropic pass-through route, only for the keys of agents whose profile enables Claude Code, whose requests come from the unmodified Claude Code binary (ADR 0034).
- Never mount `/var/run/docker.sock` into any agent or the gateway.
- Every agent container runs with `--runtime=runsc --read-only --cap-drop ALL --security-opt no-new-privileges`, as a non-root user, with memory and pids limits.
- `agentctl` accepts only fixed subcommands and validated names. Never pass free-form arguments through to `docker`.
- All versions and checksums are in `versions.env`. Never use `latest`.
- `install.sh` must stay idempotent, and must support `--check`.
- Site-specific values (IDs, hostnames, subnets) go in the site config, not in the repo.

## Working here

- Claude runs as the unprivileged user, which is not in the `docker` group. Privileged steps are run by the human (`! sudo …`), or through `sudo -u agentplane agentctl`.
- Inside an agentplane sandbox (an agent container, with no docker or sudo at all), also read `docs/sandbox-dev.md`: how to run the checks there and hand work back.
- Shell: bash with `set -euo pipefail`. Run `shellcheck` on scripts before committing.
- Run `tests/run.sh` before committing (shellcheck, unit tests, agentctl under stubs; ADR 0022), and `tests/run.sh --all` before merging to `main` (it adds the slow tracker tests).
- Unverified assumptions are marked `TODO`, with what would verify them.
- Record decisions as short ADRs in `docs/decisions/NNNN-title.md`: context, decision, consequences.
