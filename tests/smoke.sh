#!/usr/bin/env bash
# Smoke tests. Run as agentplane: sudo -u agentplane /opt/agentplane/tests/smoke.sh [test...]
# TODO: implement after Phase 1. Planned tests:
#   gateway-auth   wrong/missing token -> 401 on :4000 and :3000; valid token -> 200
#   egress-web     from a throwaway runsc container on ap-web: internet OK; 192.168.0.0/16,
#                  10/8, the host, 169.254.169.254 and 100.64/10 blocked; gateway + resolver reachable
#   egress-sealed  from ap-sealed: everything except the gateway fails
#   dns-log        a lookup from ap-web appears in /var/log/agentplane/dns.log
#   no-secrets     agent container env + filesystem contain no provider keys
#   no-docker-sock agent container has no /var/run/docker.sock
set -euo pipefail
echo "smoke tests not implemented yet" >&2
exit 1
