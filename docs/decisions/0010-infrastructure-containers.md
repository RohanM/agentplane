# 0010: How the gateway and resolver containers are built, run and supervised

Date: 2026-12-09 · Status: accepted (dry-run tested; first real run 2026-12-13). **Amended by 0016:** agent units `Want=` the gateway (no `Requires=`), so gateway restarts leave agents running. **Amended by 0024:** the units `Require=` the firewall unit and check its rules before each start. **Corrected by 0027:** `-e NAME` keeps the values off command lines, but Docker stores them in the container's config (`docker inspect ap-gateway`), readable by the docker group.

## Context
Phase 2 adds the first long-running containers: the gateway (agentgateway) and the resolver (blocky). They
handle untrusted traffic (agent requests, DNS answers from the internet), and the gateway holds secrets.
`agentctl` runs as `agentplane`, which can use Docker but not systemd. Docker restart policies would start
containers as soon as dockerd starts, before `agentplane-firewall.service` has put the rules in place.

## Decision
- **Images:** built locally from the projects' release binaries, sha256-checked against `versions.env`
  (`images/gateway`, `images/resolver`), like the ZeroClaw image. No third-party images are pulled.
- **Runtime:** same hardening as agents: `runsc`, read-only rootfs, `--cap-drop ALL`,
  `no-new-privileges`, memory and pids limits. They run as the `agentplane` user's own uid/gid, so they
  can read the group-`agentplane` secret files they are given and write their own state and logs.
- **Secrets:** the gateway gets only the files it needs, mounted one by one, read-only
  (`opencode_go_api_key`), never `secrets/claude/`. The Telegram token and the gateway's session key are
  passed through `agentctl`'s environment (`-e NAME`), never on a command line or in another file. The
  session key is the gateway's own state (`/var/lib/agentplane/gateway/session_key`), not an operator
  secret.
- **Networks:** the gateway is `gateway` at `AP_WEB_GATEWAY_IP` on ap-web and `AP_SEALED_GATEWAY_IP` on
  ap-sealed, also on ap-mcp, and its default route is ap-egress (`gw-priority`). The resolver is only on
  ap-web at `AP_WEB_RESOLVER_IP`; its DoH upstreams go out through the normal web egress rules. It binds
  port 53 as non-root through a per-container `net.ipv4.ip_unprivileged_port_start=53`.
- **Supervision:** systemd units (`agentplane-gateway`, `agentplane-resolver`), ordered after
  `agentplane-firewall.service`, run `docker start -a` on the container `agentctl` created. No Docker
  restart policy. `agentctl up/down` enables or disables the unit through `sudo`, limited to exactly
  those `systemctl enable --now` / `disable --now` commands (`host/sudoers.d/agentplane`).
- **Config:** `agentctl up` renders the config, then validates it in a throwaway container with no
  network before replacing the running one.

## Consequences
- After a reboot, nothing agentplane runs starts before the firewall unit.
- `agentplane` gains four root commands. It is root-equivalent through Docker already, so this is about
  keeping the operations narrow and visible, not about privilege.
- Agent units need the same sudo rules when `spawn` lands (Phase 4).
- To verify on the first real run: `runsc` honours the port-53 sysctl (fallback: run the resolver with
  `runc`), the gateway's default route really is ap-egress, the blocky denylist downloads from inside the
  container (where plain DNS is blocked), and the units restart the containers after a Docker restart.
