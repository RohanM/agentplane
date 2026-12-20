#!/usr/bin/env bash
# Remove trellis from this host. Run as root.
#   sudo ./uninstall.sh [--purge] --yes
#   Without --purge, keeps /var/lib/trellis (workspaces, memory), /var/lib/trellis-broker (the
#   broker's jobs), /var/log/trellis, /etc/trellis (secrets) and the trellis/* images.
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
(( YES )) || { echo "This stops all agents and removes trellis. Re-run with --yes." >&2; exit 1; }

echo "==> units"
# stop takes a pattern and matches loaded units, template instances included. disable doesn't, so the unit
# files and the .wants/ links that enable them are deleted instead.
systemctl stop 'trellis-*'
find /etc/systemd/system -name 'trellis-*' -print -delete
systemctl daemon-reload
systemctl reset-failed 'trellis-*' 2>/dev/null || true
echo "==> stopping containers"
docker ps -aq --filter label=trellis=1 | xargs -r docker rm -f
echo "==> networks"
for n in tr-web tr-sealed tr-mcp tr-egress; do docker network rm "$n" 2>/dev/null || true; done
echo "==> firewall"
# parent chain | match | our chain  (must match host/firewall/web-firewall.sh)
for spec in "DOCKER-USER|-i br-tr-web|TR-WEB-EGRESS" "INPUT|-i br-tr-web|TR-WEB-INPUT" \
            "DOCKER-USER|-i br-tr-sealed|TR-SEALED-FWD" "INPUT|-i br-tr-sealed|TR-SEALED-INPUT" \
            "INPUT|-p tcp --dport 3100|TR-BROKER-INPUT" "INPUT|-p tcp --dport 3101|TR-BROKER-INPUT"; do
  IFS='|' read -r parent match ch <<<"$spec"
  # shellcheck disable=SC2086   # match is several words, and none is a glob
  while iptables -w -D "$parent" $match -j "$ch" 2>/dev/null; do :; done
  iptables -w -F "$ch" 2>/dev/null || true; iptables -w -X "$ch" 2>/dev/null || true
done
for br in br-tr-web br-tr-sealed; do
  while ip6tables -w -D INPUT -i "$br" -j DROP 2>/dev/null; do :; done
  while ip6tables -w -D DOCKER-USER -i "$br" -j DROP 2>/dev/null; do :; done
done
rm -f /run/trellis-firewall.rules   # web-firewall.sh --check's record of the applied rules
echo "==> files"
rm -f /etc/sudoers.d/trellis /etc/sudoers.d/trellis-tendril /usr/local/sbin/trellis
rm -rf /opt/trellis
if (( PURGE )); then
  echo "==> purge: state, logs, secrets, images, user"
  rm -rf /var/lib/trellis /var/lib/trellis-broker /var/log/trellis /etc/trellis
  docker images -q --filter 'reference=trellis/*' | sort -u | xargs -r docker rmi -f
  for u in trellis trellis-broker; do
    if getent passwd "$u" >/dev/null; then userdel "$u"; fi
  done
fi
echo "Done. gVisor (runsc) left installed."
