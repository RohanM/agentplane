# 0016: Gateway restarts leave agents running; `agentctl reload`

Date: 2026-12-13 · Status: accepted (live 2026-12-13). **Amended by 0024:** agent units `Require=` the firewall unit; they used to `Want=` it.

## Context
The agent units (`agentplane-agent@`, `agentplane-pi@`) had `Requires=agentplane-gateway.service`.
- `Requires=` passes stops along. `agentctl up gateway` stops the gateway's unit before recreating the
  container, so it stopped every agent too, and then started them again.
- That killed any `agentctl run` in progress, and any agent's work in progress.
- Nothing needed it: the new gateway has the same fixed addresses on `ap-web` and `ap-sealed`, which
  agents find through `/etc/hosts`, and agents keep no connection state with it.
- ADR 0010 justifies ordering units after the firewall, which `After=` provides. It gives no reason for
  `Requires=` on the gateway.

Most gateway changes don't need a restart anyway. The gateway hot-reloads its config (keys, budgets,
model prices, routes), and agentctl already applies config that way on `spawn` and `destroy`. But there
was no command for it on its own, so profile or budget changes went through `up gateway`.

## Decision
- **Agent units `Want=` the gateway** instead of requiring it, still ordered `After=` it.
  - Starting an agent still pulls in the gateway.
  - Stopping or recreating the gateway leaves the agents running.
  - Agent units now `Require=` `docker.service` themselves, which they used to get through the gateway's
    unit.
- `up gateway` no longer restarts agents afterwards.
- **`agentctl reload`** renders the gateway config, validates it and hot-applies it, through the same
  `apply_gateway_config` as `spawn`. It doesn't restart anything.
  - It warns when the config's `config:` section changed (except `modelCatalog`), because the gateway
    reads that section only at startup. Comments and blank lines are ignored.
  - If the gateway isn't running, it installs the config for the next start.

## Consequences
- **When a restart is still needed:** a new gateway image, the gateway's environment (Telegram token,
  session key), or the startup-only `config:` settings (database, logging, metrics).
- **What a restart costs now:** only calls in flight are cut off, and new calls get "connection refused"
  for a few seconds. ZeroClaw's Telegram polling retries.
- **Verified 2026-12-13:** after `install.sh` and `agentctl up gateway`, the gateway was up 44 seconds
  and all three agent containers were still up from 10 hours before.
- **`TODO`:** whether pi retries a refused or dropped connection, or ends an `agentctl run` with an
  error. To check: `agentctl up gateway` during a `run`, then read the run's output.
- **`agentctl down gateway` leaves agents running without a gateway.** They can't reach models, Telegram
  or MCP. That's the same isolation as before, but they're no longer stopped. An emergency stop of
  everything is `kill-all`'s job (not built yet), which must stop the agents explicitly.
- Profile, budget and price changes take `install.sh` and then `agentctl reload`. That amends ADR 0015's
  note on budget changes.
- The unit files reach the host through `install.sh`, which runs `daemon-reload`. Running agents pick up
  the new dependencies without a restart.
