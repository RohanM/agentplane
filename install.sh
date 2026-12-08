#!/usr/bin/env bash
# Idempotent host setup for agentplane. Run as root.
#   sudo ./install.sh --check [--site DIR]   show what would change, change nothing
#   sudo ./install.sh         [--site DIR]   apply
set -euo pipefail

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=versions.env
source "$REPO_DIR/versions.env"

CHECK=0
SITE_DIR=""
while [[ $# -gt 0 ]]; do
  case "$1" in
    --check) CHECK=1 ;;
    --site) SITE_DIR="$2"; shift ;;
    -h|--help) sed -n '2,5p' "$0"; exit 0 ;;
    *) echo "unknown argument: $1" >&2; exit 2 ;;
  esac
  shift
done

AP_USER=agentplane
AP_HOME=/var/lib/agentplane
AP_OPT=/opt/agentplane
AP_ETC=/etc/agentplane
AP_LOG=/var/log/agentplane
HUMAN_USER="${SUDO_USER:-}"

# Default subnets; the site config may override them.
NET_WEB_SUBNET=172.30.10.0/24
NET_SEALED_SUBNET=172.30.20.0/24
NET_MCP_SUBNET=172.30.30.0/24
NET_EGRESS_SUBNET=172.30.40.0/24
if [[ -n "$SITE_DIR" ]]; then
  [[ -f "$SITE_DIR/site.env" ]] || { echo "no site.env in $SITE_DIR" >&2; exit 2; }
  # shellcheck disable=SC1091
  source "$SITE_DIR/site.env"
fi

log()  { printf '\033[1m==>\033[0m %s\n' "$*"; }
ok()   { printf '    ok: %s\n' "$*"; }
# Run a change, or only describe it in --check mode.
run()  { if (( CHECK )); then printf '    would: %s\n' "$*"; else printf '    doing: %s\n' "$*"; "$@"; fi; }
die()  { echo "error: $*" >&2; exit 1; }

preflight() {
  log "Preflight"
  [[ $EUID -eq 0 ]] || die "run as root (sudo)"
  command -v docker >/dev/null || die "docker not installed"
  [[ -e /dev/kvm ]] || echo "    note: /dev/kvm missing (only needed for future microVM runtimes)"
  [[ -n "$HUMAN_USER" ]] || die "run via sudo so the operator user (SUDO_USER) is known"
  ok "root, docker present, operator=$HUMAN_USER"
}

install_gvisor() {
  log "gVisor (runsc)"
  if command -v runsc >/dev/null; then
    ok "runsc present: $(runsc --version 2>/dev/null | head -1)"
  else
    run bash -c 'curl -fsSL https://gvisor.dev/archive.key | gpg --dearmor -o /usr/share/keyrings/gvisor-archive-keyring.gpg'
    run bash -c "echo 'deb [arch=$(dpkg --print-architecture) signed-by=/usr/share/keyrings/gvisor-archive-keyring.gpg] https://storage.googleapis.com/gvisor/releases ${GVISOR_APT_CHANNEL} main' > /etc/apt/sources.list.d/gvisor.list"
    run apt-get update
    run apt-get install -y runsc
  fi
  if docker info --format '{{json .Runtimes}}' 2>/dev/null | grep -q '"runsc"'; then
    ok "runsc registered with docker"
  else
    run runsc install          # adds the runtime to /etc/docker/daemon.json
    run systemctl restart docker
  fi
}

create_user() {
  log "System user $AP_USER"
  if id "$AP_USER" >/dev/null 2>&1; then
    ok "user exists"
  else
    run useradd --system --home-dir "$AP_HOME" --create-home --shell /usr/sbin/nologin "$AP_USER"
  fi
  if id -nG "$AP_USER" 2>/dev/null | grep -qw docker; then
    ok "$AP_USER in docker group"
  else
    run usermod -aG docker "$AP_USER"
  fi
}

create_dirs() {
  log "Directories"
  local spec path owner group mode
  for spec in \
    "$AP_OPT:root:root:0755" \
    "$AP_ETC:root:$AP_USER:0750" \
    "$AP_ETC/secrets:root:$AP_USER:0750" \
    "$AP_HOME:$AP_USER:$AP_USER:0750" \
    "$AP_HOME/agents:$AP_USER:$AP_USER:0750" \
    "$AP_LOG:$AP_USER:adm:0750"; do
    IFS=: read -r path owner group mode <<<"$spec"
    if [[ -d "$path" && "$(stat -c '%U:%G:%a' "$path")" == "$owner:$group:${mode#0}" ]]; then
      ok "$path"
    else
      run install -d -o "$owner" -g "$group" -m "$mode" "$path"
    fi
  done
}

install_files() {
  log "Repo files -> $AP_OPT (root-owned, read-only to $AP_USER)"
  run rsync -a --delete --chown=root:root --chmod=D755,F644 \
    --exclude .git --exclude site "$REPO_DIR/" "$AP_OPT/"
  run chmod 0755 "$AP_OPT/bin/agentctl"
  if [[ -L /usr/local/sbin/agentctl ]]; then ok "agentctl symlink"; else
    run ln -sf "$AP_OPT/bin/agentctl" /usr/local/sbin/agentctl
  fi
  if [[ -n "$SITE_DIR" ]]; then
    run install -m 0640 -o root -g "$AP_USER" "$SITE_DIR/site.env" "$AP_ETC/site.env"
  fi
}

install_sudoers() {
  log "sudoers: $HUMAN_USER may run agentctl as $AP_USER"
  local tmp; tmp="$(mktemp)"
  sed "s/@OPERATOR@/$HUMAN_USER/" "$REPO_DIR/host/sudoers.d/agentplane" >"$tmp"
  visudo -cf "$tmp" >/dev/null || { rm -f "$tmp"; die "sudoers template failed validation"; }
  if cmp -s "$tmp" /etc/sudoers.d/agentplane 2>/dev/null; then ok "sudoers up to date"; else
    run install -m 0440 -o root -g root "$tmp" /etc/sudoers.d/agentplane
  fi
  rm -f "$tmp"
}

create_networks() {
  log "Docker networks"
  local spec name subnet flags
  # Fixed bridge names so firewall rules can match on interface. ap-web: no inter-container traffic
  # except what web-firewall.sh accepts (agent <-> gateway/resolver).
  for spec in \
    "ap-web|$NET_WEB_SUBNET|-o com.docker.network.bridge.name=br-ap-web -o com.docker.network.bridge.enable_icc=false" \
    "ap-sealed|$NET_SEALED_SUBNET|--internal -o com.docker.network.bridge.name=br-ap-sealed" \
    "ap-mcp|$NET_MCP_SUBNET|--internal -o com.docker.network.bridge.name=br-ap-mcp" \
    "ap-egress|$NET_EGRESS_SUBNET|-o com.docker.network.bridge.name=br-ap-egress"; do
    IFS='|' read -r name subnet flags <<<"$spec"
    if docker network inspect "$name" >/dev/null 2>&1; then ok "$name"; else
      # shellcheck disable=SC2086
      run docker network create --driver bridge --subnet "$subnet" $flags "$name"
    fi
  done
}

install_firewall() {
  log "web-mode egress firewall (rules NOT yet verified: run tests/smoke.sh egress-web before web agents)"
  local backend
  backend="$(docker info --format '{{.FirewallBackend.Driver}}' 2>/dev/null || true)"
  [[ -z "$backend" || "$backend" == iptables* ]] \
    || die "docker firewall backend is '$backend'; web-firewall.sh needs iptables (DOCKER-USER)"
  if command -v ufw >/dev/null && ufw status 2>/dev/null | grep -q 'Status: active'; then
    echo "    note: ufw is active; check it doesn't conflict with DOCKER-USER rules"
  fi
  run chmod 0755 "$AP_OPT/host/firewall/web-firewall.sh"
  run "$AP_OPT/host/firewall/web-firewall.sh"
}

install_units() {
  log "systemd units"
  local unit
  for unit in "$REPO_DIR"/host/systemd/*; do
    if cmp -s "$unit" "/etc/systemd/system/$(basename "$unit")" 2>/dev/null; then ok "$(basename "$unit")"; else
      run install -m 0644 "$unit" /etc/systemd/system/
    fi
  done
  run systemctl daemon-reload
  run systemctl enable agentplane-firewall.service   # re-applies rules on every docker (re)start
  # Gateway/agent units are enabled by `agentctl up`, not here.
}

preflight
install_gvisor
create_user
create_dirs
install_files
install_sudoers
create_networks
install_firewall
install_units
log "Done$( (( CHECK )) && echo ' (check mode: nothing changed)')."
