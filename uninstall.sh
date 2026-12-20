#!/usr/bin/env bash
# Remove agentplane from this host. Run as root.
#   sudo ./uninstall.sh [--purge] --yes
#   Without --purge, keeps /var/lib/agentplane (workspaces, memory), /var/lib/agentplane-broker (the
#   broker's jobs), /var/log/agentplane, /etc/agentplane (secrets) and the agentplane/* images.
set -euo pipefail

PURGE=0 YES=0
for a in "$@"; do
  case "$a" in
    --purge) PURGE=1 ;;
    --yes) YES=1 ;;
    *) echo "unknown argument: $a" >&2; exit 2 ;;
  esac
done
[[ $EUID -eq 0 ]] || { echo "run as root" >&2; exit 1; }
(( YES )) || { echo "This stops all agents and removes agentplane. Re-run with --yes." >&2; exit 1; }

echo "==> stopping containers"
docker ps -aq --filter label=agentplane=1 | xargs -r docker rm -f
echo "==> units"
systemctl disable --now 'agentplane-*' 2>/dev/null || true
rm -f /etc/systemd/system/agentplane-*
systemctl daemon-reload
echo "==> networks"
for n in ap-web ap-sealed ap-mcp ap-egress; do docker network rm "$n" 2>/dev/null || true; done
echo "==> firewall"
# parent chain | match | our chain  (must match host/firewall/web-firewall.sh)
for spec in "DOCKER-USER|-i br-ap-web|AP-WEB-EGRESS" "INPUT|-i br-ap-web|AP-WEB-INPUT" \
            "DOCKER-USER|-i br-ap-sealed|AP-SEALED-FWD" "INPUT|-i br-ap-sealed|AP-SEALED-INPUT" \
            "INPUT|-p tcp --dport 3100|AP-BROKER-INPUT"; do
  IFS='|' read -r parent match ch <<<"$spec"
  # shellcheck disable=SC2086   # match is several words, and none is a glob
  while iptables -w -D "$parent" $match -j "$ch" 2>/dev/null; do :; done
  iptables -w -F "$ch" 2>/dev/null || true; iptables -w -X "$ch" 2>/dev/null || true
done
for br in br-ap-web br-ap-sealed; do
  while ip6tables -w -D INPUT -i "$br" -j DROP 2>/dev/null; do :; done
  while ip6tables -w -D DOCKER-USER -i "$br" -j DROP 2>/dev/null; do :; done
done
rm -f /run/agentplane-firewall.rules   # web-firewall.sh --check's record of the applied rules
echo "==> files"
rm -f /etc/sudoers.d/agentplane /usr/local/sbin/agentctl
rm -rf /opt/agentplane
if (( PURGE )); then
  echo "==> purge: state, logs, secrets, images, user"
  rm -rf /var/lib/agentplane /var/lib/agentplane-broker /var/log/agentplane /etc/agentplane
  docker images -q --filter 'reference=agentplane/*' | sort -u | xargs -r docker rmi -f
  userdel agentplane 2>/dev/null || true
  userdel agentplane-broker 2>/dev/null || true
fi
echo "Done. gVisor (runsc) left installed."
