#!/usr/bin/env bash
# Idempotent host setup for agentplane. Run as root.
#   sudo ./install.sh --check [--site DIR]   show what would change, change nothing
#   sudo ./install.sh         [--site DIR]   apply
# DIR holds site.env (copy site.example/site.env). Default: site/ in this repo (gitignored).
set -euo pipefail

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=versions.env
source "$REPO_DIR/versions.env"

usage() { sed -n '2,5p' "$0"; }
usage_err() { echo "error: $*" >&2; usage >&2; exit 2; }

CHECK=0
SITE_DIR=""
while [[ $# -gt 0 ]]; do
  case "$1" in
    --check) CHECK=1 ;;
    --site) [[ $# -ge 2 && -n "$2" ]] || usage_err "--site needs a directory"; SITE_DIR="$2"; shift ;;
    -h|--help) usage; exit 0 ;;
    *) usage_err "unknown argument: $1" ;;
  esac
  shift
done
SITE_DIR="${SITE_DIR:-$REPO_DIR/site}"

AP_USER=agentplane
AP_HOME=/var/lib/agentplane
AP_OPT=/opt/agentplane
AP_ETC=/etc/agentplane
AP_LOG=/var/log/agentplane
HUMAN_USER="${SUDO_USER:-}"

log()  { printf '\033[1m==>\033[0m %s\n' "$*"; }
ok()   { printf '    ok: %s\n' "$*"; }
# Run a change, or only describe it in --check mode.
run()  { if (( CHECK )); then printf '    would: %s\n' "$*"; else printf '    doing: %s\n' "$*"; "$@"; fi; }
die()  { echo "error: $*" >&2; exit 1; }

# Commands install.sh, agentctl and the firewall need from the host (review F4). Ubuntu 24.04 has all of them
# but docker by default; a missing one is reported here, not half-way through an install.
HOST_TOOLS=(docker python3 rsync visudo iptables ip6tables iptables-restore ip curl gpg cmp flock timeout
            systemctl systemd-analyze apt-get dpkg-query apt-mark sha256sum od install)

preflight() {
  log "Preflight"
  [[ $EUID -eq 0 ]] || die "run as root (sudo)"
  local t missing=()
  for t in "${HOST_TOOLS[@]}"; do command -v "$t" >/dev/null || missing+=("$t"); done
  (( ${#missing[@]} == 0 )) || die "missing on this host: ${missing[*]} (install them first; docker: docs.docker.com)"
  [[ -e /dev/kvm ]] || echo "    note: /dev/kvm missing (only needed for future microVM runtimes)"
  [[ -n "$HUMAN_USER" ]] || die "run via sudo so the operator user (SUDO_USER) is known"
  ok "root, host tools present, operator=$HUMAN_USER"
}

# PyYAML: bin/render.py needs it for every profile and config agentctl renders (review F4). Ubuntu's
# python3-yaml, from the distribution archive like python3 itself. Checked the way agentctl runs Python (-I).
install_python_yaml() {
  log "python3-yaml (bin/render.py)"
  if python3 -I -c 'import yaml' 2>/dev/null; then
    ok "python3 can import yaml"
  else
    run apt-get install -y python3-yaml
  fi
}

# Sourced only after preflight has confirmed we are root via sudo. No defaults: every network value comes
# from site.env, so install.sh and the firewall can't disagree. (The firewall re-validates the addresses.)
load_site() {
  log "Site config $SITE_DIR/site.env"
  [[ -f "$SITE_DIR/site.env" ]] \
    || die "no site.env in $SITE_DIR (mkdir -p site && cp site.example/site.env site/, then edit it)"
  # shellcheck disable=SC1091
  source "$SITE_DIR/site.env"
  local v
  for v in NET_WEB_SUBNET NET_WEB_DYNAMIC_RANGE NET_SEALED_SUBNET NET_SEALED_DYNAMIC_RANGE \
           NET_MCP_SUBNET NET_EGRESS_SUBNET AP_WEB_GATEWAY_IP AP_WEB_RESOLVER_IP AP_SEALED_GATEWAY_IP; do
    [[ -n "${!v:-}" ]] || die "$v is not set in $SITE_DIR/site.env (see site.example/site.env)"
  done
  ok "loaded"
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
    --exclude .git --exclude site --exclude /tmp --exclude __pycache__ "$REPO_DIR/" "$AP_OPT/"
  run chmod 0755 "$AP_OPT/bin/agentctl"
  if [[ -L /usr/local/sbin/agentctl ]]; then ok "agentctl symlink"; else
    run ln -sf "$AP_OPT/bin/agentctl" /usr/local/sbin/agentctl
  fi
  if cmp -s "$SITE_DIR/site.env" "$AP_ETC/site.env" 2>/dev/null; then ok "site.env up to date"; else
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
  # Network options can't be changed after creation, so an existing network must match exactly, never
  # "ok" on a mismatch. A mismatched network with nothing attached is removed and recreated. One with
  # containers attached is an error: Docker won't remove it, and the containers would need recreating
  # anyway, since they refer to the old network.
  # Fields: name | subnet | dynamic ip-range ("" = whole subnet) | enable_icc ("" = Docker default) | internal
  # Fixed bridge names so firewall rules can match on interface. The ip-ranges keep Docker's automatic
  # address assignment away from the fixed gateway/resolver IPs. icc=false on the agent networks: the
  # firewall accepts only agent -> gateway/resolver traffic between containers.
  local spec name subnet range icc internal want have attached
  for spec in \
    "ap-web|$NET_WEB_SUBNET|$NET_WEB_DYNAMIC_RANGE|false|false" \
    "ap-sealed|$NET_SEALED_SUBNET|$NET_SEALED_DYNAMIC_RANGE|false|true" \
    "ap-mcp|$NET_MCP_SUBNET|||true" \
    "ap-egress|$NET_EGRESS_SUBNET|||false"; do
    IFS='|' read -r name subnet range icc internal <<<"$spec"
    want="bridge=br-$name subnet=$subnet range=$range icc=$icc internal=$internal"
    if have="$(docker network inspect "$name" --format \
        'bridge={{index .Options "com.docker.network.bridge.name"}} subnet={{range .IPAM.Config}}{{.Subnet}}{{end}} range={{range .IPAM.Config}}{{.IPRange}}{{end}} icc={{index .Options "com.docker.network.bridge.enable_icc"}} internal={{.Internal}}' \
        2>/dev/null)"; then
      # Docker 29 prints an unset IPRange (a zero netip.Prefix) as "invalid Prefix" rather than "".
      have=${have/range=invalid Prefix /range= }
      if [[ "$have" == "$want" ]]; then
        ok "$name ($want)"
        continue
      fi
      attached="$(docker network inspect "$name" --format '{{range .Containers}}{{.Name}} {{end}}')"
      [[ -z "${attached// }" ]] || die "network $name exists with the wrong options, and has containers attached:
      have: $have
      want: $want
      attached: $attached
    Stop them first (sudo -u agentplane agentctl down for the gateway and resolver; agentctl destroy
    <name> --keep-workspace for agents), re-run this, then agentctl up and spawn them again."
      printf '    %s has the wrong options (have: %s), and nothing attached: recreating it\n' "$name" "$have"
      run docker network rm "$name"
    fi
    local args=(--driver bridge --subnet "$subnet" -o "com.docker.network.bridge.name=br-$name")
    [[ -n "$range" ]] && args+=(--ip-range "$range")
    [[ -n "$icc" ]] && args+=(-o "com.docker.network.bridge.enable_icc=$icc")
    [[ "$internal" == true ]] && args+=(--internal)
    run docker network create "${args[@]}" "$name"
  done
}

install_firewall() {
  log "Agent-bridge firewall (verified 2026-12-09; see docs/architecture.md Phase 1 item 11)"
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

# check_config: what would break agentctl after an install (review F4), in both modes, from this clone
# (the files about to be installed). Every profile is rendered: one that an existing agent uses must
# render, or the gateway config can't be rendered (agentctl reload, spawn, destroy, up gateway); others
# may be refused on purpose (e.g. sealed: mcp_tools) and are listed. And the firewall must accept
# site.env. In --check mode without PyYAML (installed by this script) the profiles can't be read.
check_config() {
  log "Profiles and site config"
  local p name used=() err bad=0
  if [[ -d "$AP_HOME/agents" ]]; then
    for p in "$AP_HOME"/agents/*/profile; do [[ -r "$p" ]] && used+=("$(<"$p")"); done
  fi
  if python3 -I -c 'import yaml' 2>/dev/null; then
    for p in "$REPO_DIR"/profiles/*.yaml; do
      name=$(basename "$p" .yaml)
      err=$(python3 -I "$REPO_DIR/bin/render.py" profile "$p" 2>&1 >/dev/null) && continue
      if [[ " ${used[*]} " == *" $name "* ]]; then
        echo "    ERROR: profile $name, used by an agent, doesn't render: $err" >&2; bad=1
      else
        echo "    note: profile $name can't be spawned: $err"
      fi
    done
    (( bad == 0 )) || die "fix the profiles above before installing (or destroy the agents that use them)"
    ok "every profile in use renders (in use: ${used[*]:-none})"
  else
    echo "    skipped the profile check: python3-yaml isn't installed yet (this run would install it)"
  fi
  bash "$REPO_DIR/host/firewall/web-firewall.sh" --dry-run "$SITE_DIR/site.env" >/dev/null \
    || die "the firewall rejects $SITE_DIR/site.env (above)"
  ok "site.env passes the firewall's checks"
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
load_site
check_config
install_python_yaml
install_gvisor
create_user
create_dirs
install_files
install_sudoers
create_networks
install_firewall
install_units
check_config
log "Done$( (( CHECK )) && echo ' (check mode: nothing changed)')."
