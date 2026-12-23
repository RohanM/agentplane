#!/usr/bin/env bash
# One-time host setup, run by the operator with sudo (docs/host.md). Afterwards Claude can deploy Trellis
# (trellis-deploy) and Tendril (tendril-ctl) without the operator's password. Idempotent: a rerun changes only what
# differs, and --check shows what it would change.
#   sudo scripts/host-setup.sh --repo <owner>/<repo> --allow-login <login> [--db <old tendril.db>] [--check]
# <owner>/<repo> is the GitHub repo holding trellis/ and tendril/. Before it: have trellis-deploy on its main, build Tendril
# (pnpm --dir web build && cargo build --release), and stop any Tendril already on 127.0.0.1:7777.
set -euo pipefail
PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
TR_ETC=/etc/trellis
DEPLOY_STATE=/var/lib/trellis-deploy
ETC=/etc/tendril
LIB=/usr/local/lib/tendril
STATE=/var/lib/tendril
USER_NAME=tendril
PRINCIPAL=td

CHECK=0 REPO="" LOGIN="" OLD_DB=""
usage() { sed -n '5,7p' "$0"; }
while (( $# )); do
  case "$1" in
    --check) CHECK=1 ;;
    --repo) REPO=${2:?}; shift ;;
    --allow-login) LOGIN=${2:?}; shift ;;
    --db) OLD_DB=${2:?}; shift ;;
    -h|--help) usage; exit 0 ;;
    *) usage >&2; exit 2 ;;
  esac
  shift
done

log() { printf '\033[1m==>\033[0m %s\n' "$*"; }
ok()  { printf '    ok: %s\n' "$*"; }
run() { if (( CHECK )); then printf '    would: %s\n' "$*"; else printf '    doing: %s\n' "$*"; "$@"; fi; }
die() { echo "host-setup: $*" >&2; exit 1; }

# Writes stdin to a file with an owner and mode, only when the content differs.
put() {
  local path=$1 mode=$2 owner=$3 tmp
  tmp=$(mktemp)
  cat >"$tmp"
  if cmp -s "$tmp" "$path" 2>/dev/null; then ok "$path"; else run install -m "$mode" -o "$owner" -g "$owner" "$tmp" "$path"; fi
  rm -f "$tmp"
}
# KEY=VALUE from a file, without running it.
setting() { sed -n "s/^$1=//p" "$2" | tail -1 | sed 's/^"\(.*\)"$/\1/'; }

preflight() {
  log "Preflight"
  [[ $EUID -eq 0 ]] || die "run with sudo"
  OPERATOR=${SUDO_USER:-}
  [[ "$OPERATOR" =~ ^[a-z_][a-z0-9_-]{0,31}$ && "$OPERATOR" != root ]] || die "run with sudo from the operator's account"
  [[ "$REPO" =~ ^[A-Za-z0-9-]{1,39}/[A-Za-z0-9._-]{1,100}$ ]] \
    || die "--repo <owner>/<repo> is required: the GitHub repo that holds trellis/ and tendril/"
  OWNER=${REPO%%/*}
  NAME=${REPO#*/}   # the repo's short name in grants, GITHUB_REPOS and Tendril's --repo
  [[ "$LOGIN" =~ ^[^[:space:]]+$ ]] || die "--allow-login <login> is required: the Tailscale login Tendril lets in"
  local t
  for t in git sqlite3 systemctl visudo python3 runuser ss; do command -v "$t" >/dev/null || die "$t is missing"; done
  [[ -f $TR_ETC/site.env ]] || die "no $TR_ETC/site.env: install Trellis first"
  SOURCE=$REPO_DIR/target/release/tendril
  [[ -x $SOURCE ]] || die "no $SOURCE: pnpm --dir web build && cargo build --release, as $OPERATOR"
  [[ -z $OLD_DB || -f $OLD_DB ]] || die "--db $OLD_DB: no such file"
  if ! systemctl is-active --quiet tendril.service && ss -Hltn 'sport = :7777' | grep -q .; then
    die "something already listens on port 7777: stop the old Tendril first"
  fi
  NET_MCP_SUBNET=$(setting NET_MCP_SUBNET "$TR_ETC/site.env")
  MCP_HOST=$(python3 -I -c 'import ipaddress,sys; print(ipaddress.ip_network(sys.argv[1]).network_address + 1)' \
    "$NET_MCP_SUBNET") || die "NET_MCP_SUBNET in $TR_ETC/site.env is not a subnet"
  ok "operator $OPERATOR, repo $REPO, Tendril's MCP address $MCP_HOST:3101"
}

# Trellis's site config names Tendril's user and principal (Trellis ADR 0040), maps this repo in GITHUB_REPOS under
# its own name, and opts in to trellis-deploy (Trellis ADR 0044). From now on /etc/trellis/site.env is the site
# config: trellis-deploy installs with it.
trellis_site() {
  log "Trellis site config"
  local site tmp repos entry
  site=$(cat "$TR_ETC/site.env")
  # GITHUB_REPOS keeps every other repo. It drops this repo under another name, and its name before the rename,
  # trellis=<owner>/trellis (Trellis ADR 0045).
  repos="$NAME=$REPO"
  for entry in $(setting GITHUB_REPOS "$TR_ETC/site.env"); do
    [[ "${entry#*=}" == "$REPO" || "$entry" == "trellis=$OWNER/trellis" || "${entry%%=*}" == "$NAME" ]] \
      || repos="$repos $entry"
  done
  tmp=$(mktemp)
  printf '%s\n' "$site" | grep -v -E '^(TENDRIL_USER|TENDRIL_PRINCIPAL|GITHUB_REPOS)=' >"$tmp" || true
  printf 'TENDRIL_USER=%s\nTENDRIL_PRINCIPAL=%s\nGITHUB_REPOS="%s"\n' "$USER_NAME" "$PRINCIPAL" "$repos" >>"$tmp"
  if [[ "$(setting TENDRIL_USER "$TR_ETC/site.env")" == "$USER_NAME" \
     && "$(setting TENDRIL_PRINCIPAL "$TR_ETC/site.env")" == "$PRINCIPAL" \
     && "$(setting GITHUB_REPOS "$TR_ETC/site.env")" == "$repos" ]]; then
    ok "$TR_ETC/site.env names $USER_NAME and $PRINCIPAL, and maps $NAME"
  else
    run install -m 0640 -o root -g trellis "$tmp" "$TR_ETC/site.env"
  fi
  rm -f "$tmp"
  printf 'REPO=%s\nAPPROVERS="%s"\nCHECK=tests\nOPERATOR=%s\n' "$REPO" "$OWNER" "$OPERATOR" \
    | put "$TR_ETC/deploy.env" 0644 root
}

tendril_user() {
  log "User $USER_NAME"
  if id "$USER_NAME" >/dev/null 2>&1; then
    local g
    for g in $(id -nG "$USER_NAME"); do
      [[ "$g" != docker && "$g" != trellis ]] || die "$USER_NAME is in the $g group: it must be in neither"
    done
    ok "exists"
  else
    run useradd --system --no-create-home --home-dir "$STATE" --shell /usr/sbin/nologin "$USER_NAME"
  fi
}

# The first Trellis deploy from GitHub's main: running this is the operator's approval of that commit. Later ones
# go through trellis-deploy, which checks who merged each commit.
trellis_deploy() {
  log "Trellis from GitHub's main"
  if [[ -f $DEPLOY_STATE/deployed ]]; then
    ok "deployed before: $(cat "$DEPLOY_STATE/deployed")"
    if (( CHECK )); then run trellis-deploy --check; else trellis-deploy; fi
    return
  fi
  local src=$DEPLOY_STATE/src
  run install -d -m 0700 -o root -g root "$DEPLOY_STATE"
  if (( CHECK )); then
    run git clone "https://github.com/$REPO.git" "$src"
    echo "    note: --check stops here for Trellis: it would install that clone's main and record it as deployed"
    return
  fi
  [[ -d $src/.git ]] || git clone --quiet --no-checkout "https://github.com/$REPO.git" "$src"
  git -C "$src" fetch --quiet origin main
  git -C "$src" checkout --quiet --force --detach origin/main
  [[ -f $src/trellis/host/trellis-deploy ]] || die "GitHub's main has no trellis/host/trellis-deploy yet: merge that pull request first"
  log "trellis/install.sh at $(git -C "$src" rev-parse --short HEAD)"
  SUDO_USER=$OPERATOR "$src/trellis/install.sh" --site "$TR_ETC"
  git -C "$src" rev-parse HEAD >"$DEPLOY_STATE/deployed"
  runuser -u trellis -- /usr/local/sbin/trellis reload
}

tendril_files() {
  log "Tendril's files"
  run install -d -m 0755 -o root -g root "$ETC" "$LIB"
  printf 'SOURCE=%s\nOPERATOR=%s\nOWNER=%s\n' "$SOURCE" "$OPERATOR" "$OWNER" | put "$ETC/ctl.env" 0644 root
  if [[ -f $ETC/tendril.env ]]; then
    ok "$ETC/tendril.env kept (repos added by tendril-ctl add-repo)"
  else
    printf 'ALLOW_LOGIN=%s\nMCP_LISTEN=%s:3101\nPRINCIPAL=%s\nSPROUT_PROFILE=sprout\nMAX_SPROUTS=1\nTENDRIL_REPOS="--repo %s=https://github.com/%s"\n' \
      "$LOGIN" "$MCP_HOST" "$PRINCIPAL" "$NAME" "$REPO" | put "$ETC/tendril.env" 0644 root
  fi
  put /usr/local/sbin/tendril-ctl 0755 root <"$REPO_DIR/host/tendril-ctl"
  put /etc/systemd/system/tendril.service 0644 root <"$REPO_DIR/host/tendril.service"
  local tmp
  tmp=$(mktemp)
  printf '# Installed by tendril scripts/host-setup.sh: the operator may run tendril-ctl, in these forms only.\n%s ALL=(root) NOPASSWD: /usr/local/sbin/tendril-ctl ^(install|rollback|restart|add-repo [a-z][a-z0-9-]{0,30})$\n' \
    "$OPERATOR" >"$tmp"
  visudo -cf "$tmp" >/dev/null || { rm -f "$tmp"; die "the tendril-ctl sudoers rule failed validation"; }
  put /etc/sudoers.d/tendril 0440 root <"$tmp"
  rm -f "$tmp"
}

tendril_db() {
  log "Database"
  if [[ -f $STATE/tendril.db ]]; then ok "$STATE/tendril.db"; return; fi
  run install -d -m 0700 -o "$USER_NAME" -g "$USER_NAME" "$STATE"
  if [[ -n $OLD_DB ]]; then
    # .backup copies a consistent database, with whatever the WAL still held.
    run sqlite3 "$OLD_DB" ".backup '$STATE/tendril.db'"
    run chown "$USER_NAME:$USER_NAME" "$STATE/tendril.db"
  else
    ok "none given: Tendril starts with an empty database"
  fi
}

tendril_start() {
  log "Service"
  run systemctl daemon-reload
  run systemctl enable tendril.service
  run tendril-ctl install
}

preflight
trellis_site
tendril_user
trellis_deploy
tendril_files
tendril_db
tendril_start
log "Done$( (( CHECK )) && echo ' (check mode: nothing changed)')."
