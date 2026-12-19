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
BROKER_USER=agentplane-broker
BROKER_ENV=$AP_ETC/broker.env
BROKER_RESTART=0   # set when bin/broker.py or its unit changes: a running broker is restarted at the end

log()  { printf '\033[1m==>\033[0m %s\n' "$*"; }
ok()   { printf '    ok: %s\n' "$*"; }
# Run a change, or only describe it in --check mode.
run()  { if (( CHECK )); then printf '    would: %s\n' "$*"; else printf '    doing: %s\n' "$*"; "$@"; fi; }
die()  { echo "error: $*" >&2; exit 1; }

# Commands install.sh, agentctl and the firewall need from the host (review F4). Ubuntu 24.04 has all of them
# but docker by default; a missing one is reported here, not half-way through an install.
HOST_TOOLS=(docker python3 git rsync visudo iptables ip6tables iptables-restore ip curl gpg cmp flock timeout
            systemctl apt-get dpkg dpkg-query apt-mark sha256sum od install openssl base64)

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

# gVisor, pinned (review F5): the archive key by fingerprint, the dated apt suite, the exact version, held
# so a routine `apt upgrade` doesn't move it. Each part is checked and changed only if it differs.
GVISOR_KEYRING=/usr/share/keyrings/gvisor-archive-keyring.gpg
GVISOR_LIST=/etc/apt/sources.list.d/gvisor.list
# key_fprs FILE: the primary key fingerprints in a key file (armored or not), one per line.
key_fprs() {
  local home rc=0
  home=$(mktemp -d)
  GNUPGHOME=$home gpg --batch --show-keys --with-colons "$1" 2>/dev/null \
    | awk -F: '$1=="pub"{want=1; next} $1=="fpr" && want{print $10; want=0}' || rc=1
  rm -rf "$home"
  return $rc
}
fetch_gvisor_key() {
  local tmp; tmp=$(mktemp)
  curl -fsSL https://gvisor.dev/archive.key -o "$tmp" || { rm -f "$tmp"; die "can't download the gVisor key"; }
  [[ "$(key_fprs "$tmp")" == "$GVISOR_KEY_FINGERPRINT" ]] \
    || { rm -f "$tmp"; die "gvisor.dev/archive.key isn't the pinned key $GVISOR_KEY_FINGERPRINT (versions.env)"; }
  gpg --batch --yes --dearmor -o "$GVISOR_KEYRING" "$tmp"
  rm -f "$tmp"
}
install_gvisor() {
  log "gVisor (runsc $GVISOR_VERSION)"
  [[ "${GVISOR_APT_DIST:-}" =~ ^[0-9]{8}$ && "${GVISOR_VERSION:-}" =~ ^[0-9]{8}(\.[0-9]+)?$ \
     && "${GVISOR_KEY_FINGERPRINT:-}" =~ ^[0-9A-F]{40}$ ]] \
    || die "versions.env must pin gVisor: GVISOR_APT_DIST (yyyymmdd), GVISOR_VERSION, GVISOR_KEY_FINGERPRINT"
  if [[ -s "$GVISOR_KEYRING" && "$(key_fprs "$GVISOR_KEYRING")" == "$GVISOR_KEY_FINGERPRINT" ]]; then
    ok "apt key $GVISOR_KEY_FINGERPRINT"
  else
    run fetch_gvisor_key
  fi
  local line have
  line="deb [arch=$(dpkg --print-architecture) signed-by=$GVISOR_KEYRING] https://storage.googleapis.com/gvisor/releases $GVISOR_APT_DIST main"
  if [[ "$(cat "$GVISOR_LIST" 2>/dev/null)" == "$line" ]]; then
    ok "apt suite $GVISOR_APT_DIST"
  else
    run bash -c 'printf "%s\n" "$1" >"$2"' _ "$line" "$GVISOR_LIST"
  fi
  have=$(dpkg-query -W -f '${Version}' runsc 2>/dev/null || true)
  if [[ "$have" == "$GVISOR_VERSION" ]]; then
    ok "runsc $have installed"
  else
    echo "    runsc installed: ${have:-none}; pinned: $GVISOR_VERSION"
    run apt-get update
    # The explicit version moves a held package, and may go down if the pin is older than what's installed.
    run apt-get install -y --allow-downgrades --allow-change-held-packages "runsc=$GVISOR_VERSION"
  fi
  if apt-mark showhold 2>/dev/null | grep -qx runsc; then ok "runsc held"; else run apt-mark hold runsc; fi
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
  # Only what agentctl needs at runtime. Not the tests (run from a clone: tests/run.sh, and tests/smoke.sh
  # as root, ADR 0031), orchestration/ (not agentplane: it runs from the operator's clone, ADR 0028), nor
  # Claude Code's local state and worktrees (.claude/). --delete-excluded removes them from an install made
  # before they were excluded. Nothing git doesn't track is copied either (untracked or ignored: a stray
  # secret, a scratch file; anything under images/ would also be built into an image).
  local untracked
  untracked=$(mktemp)
  { git -c safe.directory="$REPO_DIR" -C "$REPO_DIR" ls-files -z --others --exclude-standard --directory
    git -c safe.directory="$REPO_DIR" -C "$REPO_DIR" ls-files -z --others --ignored --exclude-standard --directory
  } | while IFS= read -r -d '' f; do printf '/%s\0' "$f"; done >"$untracked" \
    || die "can't list the files git doesn't track; install from a git clone"
  cmp -s "$REPO_DIR/bin/broker.py" "$AP_OPT/bin/broker.py" 2>/dev/null || BROKER_RESTART=1
  run rsync -a --delete --delete-excluded --chown=root:root --chmod=D755,F644 \
    --exclude /.git --exclude /tests --exclude /.claude --exclude /orchestration \
    --from0 --exclude-from="$untracked" \
    "$REPO_DIR/" "$AP_OPT/"
  rm -f "$untracked"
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
# may be refused on purpose (e.g. mcp_tools, until MCP backends exist) and are listed. And the firewall
# must accept site.env. In --check mode without PyYAML (installed by this script) the profiles can't be read.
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
    if [[ -n "${GITHUB_REPOS:-}" ]]; then   # ADR 0032 step 4: the repos grants.git may name
      python3 -I "$REPO_DIR/bin/render.py" github-request "$GITHUB_REPOS" >/dev/null \
        || die "GITHUB_REPOS in $SITE_DIR/site.env is refused (above)"
      ok "GITHUB_REPOS: $GITHUB_REPOS"
    fi
    # The gateway leaves out a git grant GITHUB_REPOS doesn't map, with a warning (so it can't block another
    # agent's revocation); here it stops the install. A profile no longer installed is the render's to skip.
    for name in "${used[@]}"; do
      [[ "$name" =~ ^[a-z][a-z0-9-]{0,30}$ && -f "$REPO_DIR/profiles/$name.yaml" ]] || continue
      err=$(python3 -I "$REPO_DIR/bin/render.py" github-grants "$REPO_DIR/profiles/$name.yaml" "${GITHUB_REPOS:-}" \
              2>&1 >/dev/null) \
        || { echo "    ERROR: profile $name, used by an agent, ${err#render: profile "$name" }" >&2; bad=1; }
    done
    (( bad == 0 )) || die "map those repos in GITHUB_REPOS ($SITE_DIR/site.env), or destroy the agents that use them"
    ok "every git grant in use names a repo in GITHUB_REPOS"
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
      if [[ "$(basename "$unit")" == agentplane-broker.service ]]; then BROKER_RESTART=1; fi
    fi
  done
  run systemctl daemon-reload
  run systemctl enable agentplane-firewall.service   # re-applies rules on every docker (re)start
  # Gateway/agent units are enabled by `agentctl up`, not here; the broker's by install_broker.
}

# The broker (ADR 0032): a host service, not a container. Its own system user, in neither the docker nor the
# agentplane group: it can't read the secrets, site.env or agents' state, and reaches agentctl only through
# its sudoers rule. broker.env gives it NET_MCP_SUBNET (systemd reads it as root). Restarted only when
# something it runs changed: a restart marks its running jobs lost.
install_broker() {
  log "Broker ($BROKER_USER, agentplane-broker.service)"
  if id "$BROKER_USER" >/dev/null 2>&1; then
    ok "user exists"
    local g groups
    groups=$(id -nG "$BROKER_USER") || die "can't list the groups of $BROKER_USER"
    for g in $groups; do   # whole names: grep -w would find agentplane in the user's own group agentplane-broker
      [[ "$g" != docker && "$g" != "$AP_USER" ]] \
        || die "$BROKER_USER is in the $g group; it must be in neither docker nor $AP_USER (ADR 0032): gpasswd -d $BROKER_USER $g"
    done
  else
    run useradd --system --no-create-home --home-dir /nonexistent --shell /usr/sbin/nologin "$BROKER_USER"
  fi
  local tmp; tmp="$(mktemp)"
  printf 'NET_MCP_SUBNET=%s\n' "$NET_MCP_SUBNET" >"$tmp"
  if cmp -s "$tmp" "$BROKER_ENV" 2>/dev/null; then ok "$BROKER_ENV"; else
    run install -m 0644 -o root -g root "$tmp" "$BROKER_ENV"
    BROKER_RESTART=1
  fi
  rm -f "$tmp"
  if systemctl is-enabled --quiet agentplane-broker.service 2>/dev/null \
     && systemctl is-active --quiet agentplane-broker.service; then
    if (( BROKER_RESTART )); then run systemctl restart agentplane-broker.service; else ok "running"; fi
  else
    run systemctl enable --now agentplane-broker.service
  fi
}

# GitHub through the gateway (ADR 0032 step 4): agentplane-github-token.timer renews the gateway's token, where
# the site config names a GitHub App. The App's key is the operator's to put in place (site.example/secrets.README).
install_github_timer() {
  log "GitHub token timer (agentplane-github-token.timer)"
  local timer=agentplane-github-token.timer
  if [[ -z "${GITHUB_APP_ID:-}" ]]; then
    if systemctl is-enabled --quiet "$timer" 2>/dev/null; then run systemctl disable --now "$timer"; else
      ok "off: site.env sets no GITHUB_APP_ID"
    fi
    return
  fi
  [[ -r "$AP_ETC/secrets/github/app.pem" ]] \
    || echo "    note: no App key at $AP_ETC/secrets/github/app.pem yet (site.example/secrets.README): the timer fails until it's there"
  if systemctl is-enabled --quiet "$timer" 2>/dev/null && systemctl is-active --quiet "$timer"; then ok "enabled"; else
    run systemctl enable --now "$timer"
  fi
}

main() {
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
  install_broker
  install_github_timer
  check_config
  log "Done$( (( CHECK )) && echo ' (check mode: nothing changed)')."
}

# Sourced (tests/test_install.py), it only defines the functions above.
if [[ "${BASH_SOURCE[0]}" == "$0" ]]; then main; fi
