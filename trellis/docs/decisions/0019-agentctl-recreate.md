# 0019: `agentctl recreate <agent>`

Date: 2026-12-14 · Status: accepted. **Amended by 0027:** the compare and apply of the gateway config hold the gateway-config lock. **Amended by 0034:** agents no longer hold the Claude token, so a new one needs `agentctl up gateway`, not a recreate.

## Context
An agent's container fixes, at `docker create` time: its image, its memory and pids limits, its network
and resolv.conf, its environment (model; for Claude-enabled pi agents the operator's Claude token as
`CLAUDE_CODE_OAUTH_TOKEN`, ADR 0017), and the rendered config it mounts (ZeroClaw's `config.toml`, pi's
`models.json`). Restarting the unit reuses all of that.

So after `bin/claude-token` stores a new token, running agents keep the old one. The same goes for a
rebuilt image (a new tag after a lockfile or Dockerfile change, ADR 0014), and for profile changes to
memory, pids, model, or template changes such as ADR 0011's autonomy settings. The only way to pick them
up was `destroy` + `spawn`, which wipes the agent's state (pi sessions, ZeroClaw memory and pairing) and
rotates its gateway token.

## Decision
- **`agentctl recreate <agent>`** rebuilds the agent's container from its current profile, image and
  secrets. It keeps `workspace/`, `state/` and the gateway token.
- **Shared with `spawn`:** the network setup, image build, config rendering, config check and `docker
  create` are now helpers used by both (`agent_network`, `agent_image`, `agent_render`, `agent_check`,
  `agent_create`). The hardening still comes only from `agent_docker` / `pi_docker` and `BASE_FLAGS`.
- **Order, so a bad profile never takes a running agent down:**
  1. Validate the name; the agent must exist (`token` present) with its `workspace/`, `state/` and
     `profile`. Load the profile, build the image if its tag is new, and for Claude profiles check the
     operator's token.
  2. Render the config and resolv.conf to `*.new`, and run the same offline check as `spawn` with the new
     config mounted in place of the old one (`CFG_SUFFIX=.new`). On failure only the `.new` files go;
     the agent keeps running as it was.
  3. Re-apply the gateway config if needed (below).
  4. Stop the unit, move the new files into place, `docker rm` the old container, create the new one,
     start the unit.
- **Re-rendered:** ZeroClaw's `config.toml` and pi's `models.json` (same token), and resolv.conf. That
  is what makes template and network changes take effect, and the config is ours, not the agent's
  (read-only to it). The agent's own state lives in `state/` and is untouched.
- **Gateway config:** the agent's key (allowed models, budgets, Claude) is rendered from its profile. If
  the rendered gateway config differs from the installed one, `recreate` applies it with
  `apply_gateway_config`, as `reload` does, before stopping the agent. Otherwise it leaves the gateway
  alone. The gateway config is a function of the profiles and tokens, so this can also apply other
  agents' pending profile changes: exactly what `reload` would do, and nothing `reload` wouldn't.
  The token isn't rotated (rotation stays `destroy`/`spawn` or a future `rotate`).
- **Refused:** a profile whose `kind` changed (container, unit and state layout differ): `destroy` and
  `spawn`. A missing gateway doesn't block `recreate`; it warns.
- **Failure after the stop** (e.g. `docker create` fails): agentctl says that the agent is down, its old
  container may be gone, and workspace, state and token are kept. The recovery is to fix the cause and
  rerun `agentctl recreate <agent>`: every step is safe to repeat (stopping a stopped unit and removing a
  missing container are skipped; files are re-rendered).

## Consequences
- A new Claude token reaches running agents with `agentctl recreate <agent>` per agent (ADR 0017;
  `site.example/secrets.README`). There is no "recreate all" yet: list them with `agentctl status`.
- The agent restarts: its tmpfs HOME and `/tmp` are lost, as on any restart, and an `agentctl run` or
  tmux session in progress is cut off.
- While the new config is checked, a short-lived check container shares `state/` with the running agent
  (pi `--list-models`, ZeroClaw `config list`, both offline). `TODO`: confirm neither writes to `state/`
  (diff `state/` before and after a check on the host).
- `TODO` (not yet run on the host): verify on the host, for a pi-claude agent, a pi agent and the ZeroClaw
  `assistant`:
  - `agentctl recreate <agent>` ends with "recreated", and `agentctl status` shows the unit active and the
    container recently started;
  - pi sessions are still there (`agentctl attach`, `/resume`), and ZeroClaw still answers on Telegram
    without pairing again;
  - after `bin/claude-token`, `agentctl run` on a pi-claude agent succeeds with the new token;
  - a profile edit to `memory` shows as the new limit in `agentctl status` (MEM USAGE / LIMIT);
  - a deliberately broken profile is refused before the agent stops.
