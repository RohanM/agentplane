# Trellis: what Tendril needs

Kept by the unattended runs of 2026-12-21. Phases 4 to 6 found no Trellis code change they need: everything below is merged in Trellis (ADRs 0039 to 0043) or is site configuration. This file lists what Tendril relies on, so a host check or a Trellis change can be traced to it.

## Configuration on the host

Trellis ADR 0044 does all of this, in the same repo since ADR 0045,, and `scripts/host-setup.sh` applies it (`docs/host.md`):

- **Tendril's principal** `td`, with the `tendril` profile, and `TENDRIL_USER=tendril` and `TENDRIL_PRINCIPAL=td` in the site config. The principal's profile spawns `gardener` and `sprout`.
- **The gardener profile** spawns `sprout`, and holds `grants.tendril` and push on each sprout repo, so it dominates `sprout`.
- **The `sprout` profile**, Tendril's `--sprout-profile`: pi-claude's agent with `grants.tendril` and `git: {trellis: push}`. Its own profile, because a grant on `pi-claude` would break `pi-lead`, which spawns `pi-claude` and has no Tendril grant.
- **Repos.** Every repo name passed to Tendril's `--repo` must be in `GITHUB_REPOS`, and the GitHub App installed on it.
- **Sudoers.** The `tendril` user runs `trellis --as td` and `--as td-*` with `spawn`, `run`, `status --json` and `destroy` (ADR 0040). Trellis's command is `/usr/local/sbin/trellis`.
- **A Rust toolchain in the agent image**, before sprouts can work on Tendril itself. Not done.

## Behaviour Tendril relies on, not yet seen on the host

| What | Where Tendril uses it | Trellis source |
|---|---|---|
| `status --as td` lists agents owned through a gardener (`td-g1-t1`) | the dispatcher decides whether to spawn | `owners()` walks the owner chain (read in source) |
| `run --id` started twice starts pi once, and reattaches with `--from` | restart mid-run and mid-wake | ADR 0042, tested natively in Trellis |
| `run --id <run> --cancel` on a run not yet started exits 1, "no run" | the dispatcher retries the cancel | `images/pi/trellis-run` `cancel` (read in source) |
| `--as td run td-g<goal>` runs a wake on the kept gardener container | every wake | ADR 0043 |
| `destroy` of a gardener removes its sprouts | closing a goal | ADR 0032 |
| `spawn` prints only the new name on stdout | spawn checks the name | ADR 0040 |
| the gateway sends `Host: <gateway-ip>:3101` to Tendril | every MCP call (rmcp checks Host) | not checked |

## Changes that would help later, not needed now

- **Gardener-sprout conversation.** The operator expects to rework how a gardener and a sprout talk. Today a sprout asks, exits, and a new sprout gets the answer. A sprout that waits for an answer while it runs could use a blocking `tendril_ask` that answers within the gateway's 10 s timeout, or a Trellis primitive to deliver a message into a running pi session. Neither is designed.
- **Cost per goal.** Tendril tags every agent with `goal` and `task` (ADR 0041) but does not yet read the gateway's access log. A `trellis` command that sums cost by tag would save Tendril from parsing the log.
