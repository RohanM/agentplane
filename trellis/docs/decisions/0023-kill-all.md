# 0023: `agentctl kill-all`, the emergency stop, and `agentctl resume`

Date: 2026-12-14 · Status: accepted. **Amended by 0027:** other commands hold a gateway-config lock, which kill-all never takes; they put deny-all back if kill-all ran during their apply.

## Context
The architecture lists `kill-all` as "stop all agents and switch the gateway to deny-all". ADR 0011 makes it
one of the guardrails: agents run without approvals, so the operator needs one command that stops
everything at once, whatever the agents are doing.
- Since ADR 0016, agent units only `Want=` the gateway. Stopping the gateway no longer stops the agents, so
  kill-all has to stop them itself.
- Agent units use `Restart=on-failure`, and their `ExecStop` gives `docker stop` 20 seconds per agent.
- agentplane may run only `systemctl enable|disable --now` on its own units (host/sudoers.d/agentplane).
- The Telegram route on :4100 has no auth of its own (review finding F3). It matches the dummy token in
  the path, so taking away the agents' keys would not close it.
- Under runsc, a running gateway doesn't notice a config file replaced from the host (ADR 0016).

## Decision
- **The kill switch is a file, `$AP_HOME/killed`** (`/var/lib/agentplane/killed`). It holds the time it
  was set and the agents it stopped. No container mounts that directory. Only `agentctl resume` removes
  the file, so the switch survives reboots, gateway restarts and reruns.
- **`agentctl kill-all`** goes fastest first. Each step goes on when the step before it failed:
  1. It sets the switch first. A `spawn` or `recreate` already running then refuses to start its agent:
     both check again just before `svc_enable`.
  2. It copies `gateway/deny-all.yaml` over the gateway's `config.yaml`.
  3. It runs `docker kill` on every running agent container (label `agentplane.role=agent`, so agents
     without a directory or unit are included) and on the gateway, in one call. No grace period: this is
     an emergency. An `agentctl run` or `attach` in progress dies with its container.
  4. It runs `sudo -n systemctl disable --now` on every agent unit that is enabled or not inactive, and on
     the gateway's unit, all in parallel. This stops systemd from restarting what was just killed, and
     keeps it down after a reboot. Agent names come from three places: agent directories, agent
     containers and loaded `agentplane-agent@*`/`agentplane-pi@*` units. A profile that no longer renders
     doesn't get in the way. **These commands are already allowed by sudoers, which isn't changed.**
  5. It checks again, and kills a second time whatever still runs: a unit in its 10-second restart
     window could have restarted its container.

  It prints what it killed and which units it stopped. **It exits 1** with the list of what failed, or of
  what it can't confirm is stopped (for example, docker not answering). Every docker and systemctl call
  has a timeout. Running it again is safe: it keeps the original time and stops whatever came back.
- **Deny-all means the gateway is stopped, and also configured to deny.** `gateway/deny-all.yaml` is a
  fixed file that is never rendered. It has the `config:` section and nothing else: no `llm`, `mcp`,
  `gateways` or `routes`. So nothing listens on :4000, :3000 or :4100, whatever any route would have
  allowed. That includes Telegram, which a "no keys" config would have left open.
  - Stopping the gateway is the strongest deny there is, and it doesn't depend on how hot reload behaves
    under runsc.
  - The deny-all config covers every way the gateway can come back while the switch is set: a unit that
    restarts it, a root `systemctl start`, or `reload` with a gateway someone started by hand.
  - The container is stopped, not removed, so `agentctl logs gateway` still shows the gateway's log up to
    the kill, for working out what happened.
  - The resolver keeps running. It serves only `web` agents, and none run.
- **While the switch is set:**
  - `spawn`, `recreate`, `up gateway` and plain `up` are refused. `up resolver` still works.
  - Any gateway config agentctl installs (`reload`, `destroy`) is the deny-all one:
    `render_gateway_config` returns it whatever the profiles say. `reload` says so.
  - `status` and `ps` start with a `*** KILLED since …` banner.
  - `destroy`, `down`, `logs` and `up resolver` work as usual. `run`, `attach`, `push`, `pull` and `diag`
    need a running container, so they fail.
- **`agentctl resume`** first checks that the normal gateway config renders: profiles, tokens and prices.
  If it doesn't, the agents stay killed and resume says why. Then it removes the switch and runs `up gateway`
  (recreate, validate, start). **Agents stay stopped.** Resume lists them, and the operator starts each
  one deliberately with `agentctl recreate <agent>` (ADR 0019), which keeps workspace, state and token.
  Without the switch set, resume does nothing and exits 0.

## Consequences
- The emergency stop doesn't depend on the agents, on the gateway or its hot reload, on profiles
  rendering, or on Python. It needs docker, or systemd through the sudo rules agentplane already has.
- `docker kill` is SIGKILL: an agent's last writes to `state/` (pi sessions, ZeroClaw memory) can be cut
  off. The gateway's SQLite budget store can lose its last write. SIGKILL can't corrupt SQLite.
- There is no lock between kill-all and a running spawn or recreate. kill-all must never wait on a hung
  command. The second check before `svc_enable` and kill-all's own check (step 5) cover most of the race.
  A container started in the moment between those two checks is caught by running kill-all again.
- Spawn's own message after a refused start says to `destroy` the half-made agent. After `resume`,
  `recreate` works too, and keeps it.
- There is no `up <agent>` yet. `recreate` is the way back, which also re-renders the agent's config.
- Kept by the operator, for now (quiz A7, A10, 2026-12-14): agents stay stopped after `resume`; SIGKILL with
  no grace period; the gateway's admin (15000, loopback) and readiness (15021) ports stay up under the
  deny-all config.
- **`TODO` (not yet run on the host):**
  - `agentctl kill-all` with the live agents: it ends with `KILLED` and exits 0, the time is a few
    seconds, `status` shows the banner and every agent unit inactive, `docker ps` shows no
    `zc-`/`pi-`/`ap-gateway` container, and `agentctl diag` fails (the container isn't running).
  - `docker kill` stops runsc containers within seconds. Check: time the kill-all above.
  - The units stay stopped after the kill. Wait 15 s (longer than `RestartSec`), then check `status` again.
  - The gateway starts with the deny-all config. As root: `systemctl start agentplane-gateway`; its
    log shows `loaded config from`, nothing listens on 4000/3000/4100, and from a throwaway container on
    ap-web, `curl http://gateway:4000/` is refused. Then `agentctl kill-all` again.
  - Hot reload into deny-all closes the listeners under runsc, as it does natively (verified natively
    only, v1.8.1).
  - `agentctl resume` brings the gateway back with every agent's key, and `agentctl recreate <agent>`
    brings each agent back working: Telegram for `assistant`, `agentctl run` for a pi agent.
