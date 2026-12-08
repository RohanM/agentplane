# web-mode egress firewall

- `web-firewall.sh`: idempotent iptables rules for the agent bridges (`br-ap-web`, `br-ap-sealed`). Reads and validates `/etc/agentplane/site.env`; fails closed. See the header for the design.
- `../systemd/agentplane-firewall.service`: re-applies the rules whenever docker.service (re)starts.

**Status: not yet run.** Phase 1 must verify, from a throwaway `runsc` container on `ap-web`:
- internet works; 10/8, 192.168/16, the host, 169.254.169.254 and 100.64/10 are blocked
- the gateway (3000/4000/4100) and resolver (53) are reachable; other agents are not
- the rules survive `systemctl restart docker` and a reboot (Docker 29.x; watch for a start-up race)
- `docker info` shows the iptables firewall backend, not nftables (with nftables, DOCKER-USER is unused)
- ufw is not interfering
- the gVisor (`runsc`) default netstack still passes through host netfilter. Never use `--network=host`.
