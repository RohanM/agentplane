#!/usr/bin/env bash
# Remove agentplane from this host. Run as root.
#   sudo ./uninstall.sh [--purge] --yes
#   Without --purge, keeps /var/lib/agentplane (workspaces, memory), /var/log/agentplane
#   and /etc/agentplane (secrets).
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
# PENDING(phase0 item 8): remove the DOCKER-USER rules that install.sh added
echo "==> files"
rm -f /etc/sudoers.d/agentplane /usr/local/sbin/agentctl
rm -rf /opt/agentplane
if (( PURGE )); then
  echo "==> purge: state, logs, secrets, user"
  rm -rf /var/lib/agentplane /var/log/agentplane /etc/agentplane
  userdel agentplane 2>/dev/null || true
fi
echo "Done. gVisor (runsc) left installed."
