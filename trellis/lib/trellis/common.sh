# shellcheck shell=bash
# trellis library, sourced by bin/trellis (never run directly). Shared helpers: names, site config, image tags, systemd units.

NAME_RE='^[a-z][a-z0-9-]{0,30}$'
valid_name()    { [[ "$1" =~ $NAME_RE ]] || die "invalid name: $1"; }
valid_profile() { valid_name "$1"; [[ -f "$TR_OPT/profiles/$1.yaml" ]] || die "no such profile: $1"; }
container_for() {
  case "$1" in
    gateway)  echo tr-gateway ;;
    resolver) echo tr-dns ;;
    *)        agent_container "$1" "$(agent_kind "$1")" ;;
  esac
}



load_site() {
  [[ -r "$TR_ETC/site.env" ]] || die "$TR_ETC/site.env missing (run install.sh)"
  # shellcheck disable=SC1091
  source "$TR_ETC/site.env"
}

# Hardening shared by every container trellis runs (agents add their own limits on top).
BASE_FLAGS=(--runtime=runsc --read-only --cap-drop ALL --security-opt no-new-privileges
            --tmpfs /tmp --label trellis=1)
# Limits for the one-shot helper containers (agent_chown, agent_wipe, the gateway's and resolver's config
# validation): short-lived, but limited like everything else (ADR 0031). The size of the
# gateway's own limits, which run the same binary; agent config checks use the agent's limits instead.
# TODO: confirm on the host that a wipe of a large workspace and agentgateway --validate-only fit.
HELPER_LIMITS=(--memory 256m --memory-swap 256m --pids-limit 256)
# Infrastructure containers run as the trellis user's own uid/gid: they can read the group-trellis
# secret files they're given and write their own state and logs, and are never root.
INFRA_USER="$(id -u):$(id -g)"

# Image tags: the upstream version plus a hash of the image directory, so a change to a Dockerfile or a
# copied file builds a new image (`up`/`spawn`), not only a version bump. Old images stay until pruned.
# image_tag NAME VERSION [BUILD_ARG=VALUE...]: build args given here go into the hash too, so bumping any
# pin in versions.env that the image uses also builds a new one. With none, the hash is the same as before.
image_tag() {
  local name=$1 version=$2 hash; shift 2
  hash=$({ cd "$TR_OPT/images/$name" && find . -type f -print0 | LC_ALL=C sort -z | xargs -0 sha256sum
           if (( $# )); then printf '%s\n' "$@"; fi; } | sha256sum | cut -c1-12)
  echo "trellis/$name:$version-$hash"
}
# Build args of each image, hashed into its tag too: a new BASE_IMAGE digest builds new images (review F5).
GW_BUILD_ARGS=("BASE_IMAGE=$BASE_IMAGE" "AGENTGATEWAY_VERSION=$AGENTGATEWAY_VERSION"
               "AGENTGATEWAY_ASSET=$AGENTGATEWAY_ASSET" "AGENTGATEWAY_SHA256=$AGENTGATEWAY_SHA256")
DNS_BUILD_ARGS=("BASE_IMAGE=$BASE_IMAGE" "BLOCKY_VERSION=$BLOCKY_VERSION" "BLOCKY_ASSET=$BLOCKY_ASSET"
                "BLOCKY_SHA256=$BLOCKY_SHA256")
ZC_BUILD_ARGS=("BASE_IMAGE=$BASE_IMAGE" "ZEROCLAW_VERSION=$ZEROCLAW_VERSION" "ZEROCLAW_ASSET=$ZEROCLAW_ASSET"
               "ZEROCLAW_SHA256=$ZEROCLAW_SHA256")
GW_SECRETS=(opencode_go_api_key telegram_bot_token)
# The pi image's build args (ensure_pi_image), also hashed into its tag: it carries pins besides pi's own
# (Node, Claude Code, agentgateway; ADR 0017, 0021).
PI_BUILD_ARGS=("NODE_IMAGE=$NODE_IMAGE" "PI_VERSION=$PI_VERSION"
               "CLAUDE_CODE_VERSION=$CLAUDE_CODE_VERSION" "CLAUDE_CODE_SHA256=$CLAUDE_CODE_SHA256"
               "AGENTGATEWAY_VERSION=$AGENTGATEWAY_VERSION" "AGENTGATEWAY_ASSET=$AGENTGATEWAY_ASSET"
               "AGENTGATEWAY_SHA256=$AGENTGATEWAY_SHA256"
               "GH_VERSION=$GH_VERSION" "GH_ASSET=$GH_ASSET" "GH_SHA256=$GH_SHA256")

# Image tags are computed lazily, when a subcommand first needs one, and cached per invocation: status, ps,
# logs, notify, diag and usage/validation errors never hash the image directories.
GW_IMAGE="" DNS_IMAGE="" ZC_IMAGE="" PI_IMAGE=""
gw_image_tag()  { [[ -n "$GW_IMAGE" ]]  || GW_IMAGE=$(image_tag gateway "$AGENTGATEWAY_VERSION" "${GW_BUILD_ARGS[@]}"); }
dns_image_tag() { [[ -n "$DNS_IMAGE" ]] || DNS_IMAGE=$(image_tag resolver "$BLOCKY_VERSION" "${DNS_BUILD_ARGS[@]}"); }
zc_image_tag()  { [[ -n "$ZC_IMAGE" ]]  || ZC_IMAGE=$(image_tag zeroclaw "$ZEROCLAW_VERSION" "${ZC_BUILD_ARGS[@]}"); }
pi_image_tag()  { [[ -n "$PI_IMAGE" ]]  || PI_IMAGE=$(image_tag pi "$PI_VERSION" "${PI_BUILD_ARGS[@]}"); }

# tmp_dir: create this command's temporary directory, $TMP_DIR, removed when trellis exits (on_exit).
TMP_DIR=""
tmp_dir() { [[ -n "$TMP_DIR" ]] || TMP_DIR=$(mktemp -d); }

AGENTS_DIR=$TR_HOME/agents
ZC_UID=10001            # the images' agent user (zc, pi); agents never run as trellis's uid
HELPER_IMAGE=""         # image for the one-shot chown/wipe containers; spawn/destroy set the agent's own

# render COMMAND ARGS...: profile parsing and config rendering (bin/render.py validates every value).
# Loaded as a module, not run as a script, so Python uses the bytecode install.sh compiles instead of compiling
# the whole file on every call. Loaded by path: sys.path stays as -I leaves it.
render() {
  python3 -I -c 'import importlib.util as u, sys; s = u.spec_from_file_location("render", sys.argv.pop(1))
m = u.module_from_spec(s); s.loader.exec_module(m); m.main()' "$TR_OPT/bin/render.py" "$@"
}

# ensure_image TAG DIR BUILD_ARG=VALUE...: build images/DIR once per tag (versions are in the tag).
ensure_image() {
  local tag=$1 dir=$2 a; shift 2
  docker image inspect "$tag" >/dev/null 2>&1 && return 0
  local args=()
  for a in "$@"; do args+=(--build-arg "$a"); done
  say "building $tag"
  docker build -q "${args[@]}" -t "$tag" "$TR_OPT/images/$dir" >/dev/null
}

# The units only supervise containers trellis has created; trellis may run exactly these systemctl
# commands as root (host/sudoers.d/trellis). Units start after the firewall (ADR 0010).
svc_enable()  { sudo -n /usr/bin/systemctl enable --now "trellis-$1.service"; }
svc_disable() { sudo -n /usr/bin/systemctl disable --now "trellis-$1.service"; }
# svc_stop UNIT: disable and stop the unit if it is enabled or running (its ExecStop stops the container).
svc_stop() {
  if systemctl is-enabled --quiet "trellis-$1.service" 2>/dev/null \
     || systemctl is-active --quiet "trellis-$1.service" 2>/dev/null; then
    svc_disable "$1"
  fi
}

down_one() {
  local c; c=$(container_for "$1")
  svc_stop "$1"
  docker rm -f "$c" >/dev/null 2>&1 || true
}
