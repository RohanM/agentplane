# 0018: A persistent HOME for agents

Date: 2026-12-13 · Status: speculative (drafted, not to be built until there's signal it's worth it)

## Context
Agent containers run with a read-only root filesystem (CLAUDE.md invariant). What an agent can write:

| Path | Backing | Survives a restart |
|---|---|---|
| `/workspace` | host dir `agents/<name>/workspace` | yes, until `destroy` |
| state dir (`~/.pi/agent`, `~/.zeroclaw`) | host dir `agents/<name>/state` | yes, until `destroy` |
| HOME (`/home/pi`, `/home/zc`) | tmpfs (256 MiB pi, 64 MiB ZeroClaw) | no |
| `/tmp` | tmpfs | no |

So agents can edit files and run builds and tests. But anything a tool keeps under HOME vanishes on
restart:
- user-level installs (`pip install --user`, `npm --prefix ~/.local`, `~/.cargo`, `uv`, `go install`)
- caches (`~/.cache`, `~/.npm`)
- tool state and history, such as Claude Code's `~/.claude` (ADR 0017 points that at the state
  volume instead)

The tmpfs also counts against the container's memory limit.

## Decision (if built)
- **HOME becomes a host directory**, `agents/<name>/home` (uid 10001, mode 0750), mounted read-write.
  `destroy` removes it.
- **The state volume stays a separate mount**, under the new HOME as now. ADR 0013's push/pull keeps
  working on `/workspace` only.
- **`PATH` gains `~/.local/bin`**, so user-level installs are found after a restart.
- **The rootfs stays read-only.** System packages still come only from the image. An agent that needs
  a toolchain gets it through its profile's image, not through `apt` at runtime.

## Consequences
- **Disk:** the space moves from RAM to the host's disk, which needs a quota or monitoring
  (`agentctl ps` could show it).
- **Persistence:** whatever a compromised agent drops into HOME persists across restarts (shell rc
  files, `~/.local/bin` shims). Today a restart clears that. `/workspace` already persists, so this
  widens the surface rather than creating it.
- **Restarts:** "restart to get a clean HOME" no longer works. `destroy` and `spawn` do.

## Signal to look for before building
- Agents repeatedly reinstalling the same user-level tools, or failing on a missing tool after a
  restart.
- The tmpfs HOME filling up, or pushing an agent into its memory limit.
- Tool state (logins, histories, caches) that we want to keep and that has no `XDG_*`, or other
  setting, to move it onto the state volume.
