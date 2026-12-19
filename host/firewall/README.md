# web-mode egress firewall

- `web-firewall.sh`: idempotent iptables rules for the agent bridges (`br-ap-web`, `br-ap-sealed`) and the broker's port. Reads and validates `/etc/agentplane/site.env`; fails closed. Applies atomically (one `iptables-restore --noflush` commit); `--check` confirms the last applied rules are still in place; `--dry-run` prints them. See the header for the design.
- `../systemd/agentplane-firewall.service`: re-applies the rules whenever docker.service (re)starts. `systemctl reload agentplane-firewall` re-applies them without restarting anything.
- The gateway, resolver and agent units `Require=` the firewall unit and run `web-firewall.sh --check` before each start, so they fail closed (ADR 0024). So does the broker's (ADR 0032).
- The broker's port (3100, on the host's `br-ap-mcp` address) is open to `br-ap-mcp` alone, where only the gateway is attached: the broker trusts the agent name in the gateway's header. Not yet checked on the host (see ADR 0032, "The broker").

**Status: verified on the host 2026-12-09** (docs/architecture.md, Phase 1 item 11), before the atomic apply of ADR 0024, which still has to be re-run there. The checks, from a throwaway `runsc` container on `ap-web`:
- internet works; 10/8, 192.168/16, the host, 169.254.169.254 and 100.64/10 are blocked
- the gateway (3000/4000/4100) and resolver (53) are reachable; other agents are not (4200, GitHub, added by ADR 0032
  step 4: not yet checked on the host)
- the rules survive `systemctl restart docker` and a reboot (Docker 29.x; watch for a start-up race)
- `docker info` shows the iptables firewall backend, not nftables (with nftables, DOCKER-USER is unused)
- ufw is not interfering
- the gVisor (`runsc`) default netstack still passes through host netfilter. Never use `--network=host`.
