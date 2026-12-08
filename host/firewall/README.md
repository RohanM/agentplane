# web-mode egress firewall

PENDING(phase0 item 8). Intent:

- From the `ap-web` subnet, DROP traffic to RFC1918, 169.254.0.0/16 (metadata), 100.64.0.0/10 (CGNAT/Tailscale), 127.0.0.0/8, multicast, the host's own addresses, and IPv6 fc00::/7 + fe80::/10.
- ALLOW the gateway and resolver IPs, and established/related traffic.
- The rules go in the `DOCKER-USER` chain (forwarded traffic) and `INPUT` (traffic addressed to the host).
- The rules must survive Docker restarts and reboots. Smoke test: `tests/smoke.sh egress-web`.
