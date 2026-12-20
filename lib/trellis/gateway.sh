# shellcheck shell=bash
# trellis library, sourced by bin/trellis (never run directly). The gateway: config rendering and hot apply, container, reload (ADR 0003, 0016).

# ---------------------------------------------------------------- gateway
# Keys for every agent with a token under $AGENTS_DIR; MCP rules deny every tool (ADR 0024).
# While the kill switch is set, the deny-all config instead (ADR 0023).
render_gateway_config() {
  if killed; then cat "$DENY_ALL_CONFIG"; return; fi
  render_normal_gateway_config
}

# The normal config, whatever the kill switch says (resume checks it before lifting the switch). It holds
# trellis's notify key and the site's Telegram ID for the notify route (ADR 0029), the claude-* route's
# auth if the gateway gets the Claude token (ADR 0034), the broker's address from NET_MCP_SUBNET, the
# GitHub repos grants may name (GITHUB_REPOS, ADR 0032), and Tendril's MCP target if the site has Tendril
# (TENDRIL_USER, ADR 0039).
render_normal_gateway_config() {
  load_site
  ensure_notify_key
  local claude=no
  claude_token_stored && claude=yes
  render gateway "$TR_OPT/gateway/config.template.yaml" "$AGENTS_DIR" "$TR_OPT/profiles" "$NOTIFY_KEY" \
    "${TELEGRAM_USER_ID:-}" "$claude" "${NET_MCP_SUBNET:-}" "${GITHUB_REPOS:-}" "${TENDRIL_USER:-}"
}

# The operator's Claude token (ADR 0017, 0034), from bin/claude-token. Only the gateway gets it: mounted
# read-only when the file exists, and set as Authorization on the claude-* route. Whether it exists is
# decided here alone: the mount, render.py's yes/no and the check before a hot reload all ask this.
CLAUDE_TOKEN_FILE=$SECRETS/claude/operator.oauth_token
GW_CLAUDE_TOKEN=/run/secrets/claude_oauth_token
claude_token_stored() { [[ -f "$CLAUDE_TOKEN_FILE" ]]; }

gateway_running() { [[ "$(docker inspect -f '{{.State.Running}}' tr-gateway 2>/dev/null)" == true ]]; }

# The gateway's DNS. Docker's embedded DNS (127.0.0.11) doesn't work under runsc (see the agents section),
# so the gateway gets its own resolv.conf: the resolver on tr-web first (its lookups are logged and
# filtered like the agents'; the firewall already allows tr-web -> resolver:53), then 1.1.1.1 via
# tr-egress, so a resolver outage doesn't take down every agent's model and Telegram access.
GW_RESOLV=$TR_HOME/gateway.resolv.conf
write_gw_resolv() {
  load_site
  (umask 022; printf 'nameserver %s\nnameserver 1.1.1.1\noptions ndots:0 timeout:2 attempts:2\n' \
     "$TR_WEB_RESOLVER_IP" >"$GW_RESOLV")
}

# gw_lock: take the gateway-config lock, held until this trellis exits (review F8). Every command that
# renders, compares or installs the gateway config, or changes the token files it is rendered from, takes
# it first (spawn, recreate, destroy, reload, up gateway, resume; apply_gateway_config as a safety net), so
# two of them can't interleave: a render that misses another command's token change, or two writers on
# config.yaml.new and the container's config.yaml.tmp. Re-entrant within one trellis. The lock file is in
# trellis's home, which no container mounts (not $GW_DIR: the gateway could hold a lock there).
# kill-all never takes it: an emergency stop must not wait (ADR 0023). Instead, a command that installed
# a config re-checks the kill switch afterwards (kill_switch_wins).
GW_LOCK=$TR_HOME/gateway.lock
GW_LOCKED=0
gw_lock() {
  (( GW_LOCKED )) && return 0
  local fd
  exec {fd}>>"$GW_LOCK" || die "can't open the lock file $GW_LOCK"
  if ! flock -n "$fd"; then
    say "waiting for another trellis command to finish with the gateway config ($GW_LOCK)"
    flock -w 300 "$fd" || die "another trellis has held $GW_LOCK for 5 minutes; see: ps -u trellis -f"
  fi
  GW_LOCKED=1
}

# kill_switch_wins: after installing a config, if kill-all set the switch meanwhile (it doesn't wait for
# the lock), put the deny-all config back over whatever this command installed, and stop.
kill_switch_wins() {
  killed || return 0
  cmp -s "$DENY_ALL_CONFIG" "$GW_DIR/config.yaml" && return 0
  cp "$DENY_ALL_CONFIG" "$GW_DIR/config.yaml.deny" && mv -f "$GW_DIR/config.yaml.deny" "$GW_DIR/config.yaml"
  die "kill-all ran meanwhile: the deny-all gateway config is back in place; nothing else was changed after it"
}

# apply_gateway_config [--no-reload]: render and validate the gateway config, then install it.
# A running gateway reloads config.yaml when it changes, but under runsc it only notices changes made
# inside its sandbox: a file replaced from the host goes unseen (found 2026-12-13; the same swap reloads
# natively). So for a running gateway the validated file is written from inside the container, and the
# reload is confirmed from its log. --no-reload: just install the file (the caller recreates the gateway).
apply_gateway_config() {
  gw_lock
  install -d -m 0700 "$GW_DIR"
  write_gw_resolv
  ensure_gateway_tls   # the GitHub listener's certificate (github.sh)
  render_gateway_config >"$GW_DIR/config.yaml.new" || die "rendering the gateway config failed"
  gw_image_tag
  # gateway-start, the image's entrypoint, makes the GitHub token's files first: the config names them.
  gw_docker run --rm "${HELPER_LIMITS[@]}" --network none --entrypoint gateway-start "$GW_IMAGE" -f /data/config.yaml.new \
    --validate-only >/dev/null || die "gateway config failed validation (see above)"
  if [[ "${1:-}" == --no-reload ]] || ! gateway_running; then
    mv "$GW_DIR/config.yaml.new" "$GW_DIR/config.yaml"
    kill_switch_wins
    return
  fi
  # A gateway has the Claude token only if it was stored when the container was created, and would refuse
  # a config that names the missing file (the old config stays). Say so now rather than time out below.
  if ! killed && claude_token_stored && ! docker exec tr-gateway test -f "$GW_CLAUDE_TOKEN"; then
    die "the running gateway has no Claude token (it was stored after the gateway started, or the gateway" \
        "predates ADR 0034); restart it to load it: trellis up gateway"
  fi
  # Likewise a gateway started before the GitHub listener (ADR 0032 step 4) has no token files to read.
  if ! killed && ! docker exec tr-gateway test -f /tmp/github/api_token; then
    die "the running gateway predates its GitHub listener (no /tmp/github in it); restart it: trellis up gateway"
  fi
  local since
  since=$(date -u +%Y-%m-%dT%H:%M:%S.%NZ)
  docker exec -i tr-gateway sh -c 'cat >/data/config.yaml.tmp && mv -f /data/config.yaml.tmp /data/config.yaml' \
    <"$GW_DIR/config.yaml.new"
  rm -f "$GW_DIR/config.yaml.new"
  for _ in {1..20}; do
    # Not grep -q: it exits at the first match, and docker's SIGPIPE would fail the pipeline (pipefail).
    if docker logs --since "$since" tr-gateway 2>&1 | grep 'loaded config from' >/dev/null; then
      kill_switch_wins
      return 0
    fi
    sleep 0.5
  done
  die "the gateway didn't reload its config within 10s; restart it: trellis up gateway"
}

# gw_docker run|create ARGS...: docker with the gateway's hardening, mounts and secret env. Secret values
# pass through this process's environment (-e NAME), never on a command line. Docker keeps them in the
# container's config, which `docker inspect tr-gateway` shows to the docker group (review F10, ADR 0027):
# the token goes into a route path through $ENV (ADR 0008). Accepted by the operator (ADR 0027, F10):
# trellis can read the secret file anyway, so reading it from a file instead isn't pursued.
gw_docker() {
  local verb=$1 claude=(); shift
  claude_token_stored && claude=(-v "$CLAUDE_TOKEN_FILE:$GW_CLAUDE_TOKEN:ro")
  SESSION_KEY=$(<"$GW_DIR/session_key") TELEGRAM_BOT_TOKEN=$(<"$SECRETS/telegram_bot_token") \
  docker "$verb" "${BASE_FLAGS[@]}" --user "$INFRA_USER" \
    -e SESSION_KEY -e TELEGRAM_BOT_TOKEN \
    -v "$GW_DIR:/data" \
    -v "$GW_RESOLV:/etc/resolv.conf:ro" \
    -v "$SECRETS/opencode_go_api_key:/run/secrets/opencode_go_api_key:ro" \
    "${claude[@]}" \
    "$@"
}

# up gateway replaces the gateway's container without a window where a failure leaves nothing (review F6):
# the new container is created first, as tr-gateway-next, while the old one keeps running. Only then is the
# old one stopped (its unit disabled: the only stop sudoers allows) and removed, and the new one renamed and
# started. If anything fails after the old one is stopped, up_gateway_failed (on trellis's exit) starts
# whichever gateway container exists, so the unit isn't left disabled with no gateway.
# Creating a second container with the gateway's fixed addresses works because Docker assigns a static IP
# when a container starts, not when it is created. TODO: verify on the host (`trellis up gateway` with the
# gateway running ends with "gateway up"; if Docker refused, it fails at the create, with the old gateway
# untouched).
GW_NEXT=tr-gateway-next
GW_SWAPPING=0
up_gateway_failed() {
  (( GW_SWAPPING )) || return 0
  GW_SWAPPING=0
  echo "trellis: up gateway failed while replacing the gateway's container (see above)." >&2
  if killed; then
    echo "trellis: the kill switch is set, so the gateway stays down." >&2
    return 0
  fi
  if ! docker container inspect tr-gateway >/dev/null 2>&1 && docker container inspect "$GW_NEXT" >/dev/null 2>&1; then
    docker rename "$GW_NEXT" tr-gateway >/dev/null 2>&1 || true
  fi
  if docker container inspect tr-gateway >/dev/null 2>&1 && svc_enable gateway >/dev/null 2>&1; then
    echo "trellis: started the gateway container that exists again (trellis-gateway enabled); check" \
         "trellis status, then retry: trellis up gateway" >&2
  else
    echo "trellis: the gateway is DOWN and its unit may be disabled. Fix the cause, then: trellis up gateway" >&2
  fi
}

up_gateway() {
  refuse_if_killed "up gateway"
  load_site
  local s missing=()
  for s in "${GW_SECRETS[@]}"; do [[ -s "$SECRETS/$s" ]] || missing+=("$s"); done
  (( ${#missing[@]} == 0 )) || die "missing in $SECRETS: ${missing[*]} (see site.example/secrets.README)"
  gw_image_tag
  ensure_image "$GW_IMAGE" gateway "${GW_BUILD_ARGS[@]}"
  gw_lock
  install -d -m 0700 "$GW_DIR"
  # The gateway's session key is its own state, not a provider secret: generated once, kept here.
  [[ -s "$GW_DIR/session_key" ]] || (umask 077; od -An -N32 -tx1 /dev/urandom | tr -d ' \n' >"$GW_DIR/session_key")
  apply_gateway_config --no-reload
  docker rm -f "$GW_NEXT" >/dev/null 2>&1 || true   # left by an earlier up that failed
  gw_docker create --name "$GW_NEXT" --label trellis.role=gateway --memory 256m --pids-limit 256 \
    --network "name=tr-egress,gw-priority=100" \
    --network "name=tr-web,ip=$TR_WEB_GATEWAY_IP,alias=gateway" \
    --network "name=tr-sealed,ip=$TR_SEALED_GATEWAY_IP,alias=gateway" \
    --network "name=tr-mcp,alias=gateway" \
    "$GW_IMAGE" >/dev/null || die "creating the new gateway container failed; the running gateway is unchanged"
  if killed; then
    docker rm -f "$GW_NEXT" >/dev/null 2>&1 || true
    refuse_if_killed "up gateway"
  fi
  # From here a failure leaves the gateway down unless up_gateway_failed brings it back.
  GW_SWAPPING=1
  svc_stop gateway
  docker rm -f tr-gateway >/dev/null 2>&1 || true
  docker rename "$GW_NEXT" tr-gateway
  refuse_if_killed "starting the gateway"   # kill-all ran during this up
  svc_enable gateway
  GW_SWAPPING=0
  # Agents keep running across this: their units only Want= the gateway's (ADR 0016), and the new gateway
  # has the same addresses. Calls made while it was down failed; agents retry or report the error.
  say "gateway up ($TR_WEB_GATEWAY_IP on tr-web, $TR_SEALED_GATEWAY_IP on tr-sealed)"
  # A new container has no GitHub token (it lives in the container's tmpfs): mint one now rather than at the
  # timer's next run (github.sh).
  if [[ -n "${GITHUB_APP_ID:-}" ]] && ! github_mint; then
    say "warning: no GitHub token for the new gateway yet (above); git and gh through it fail until" \
        "trellis github-token succeeds (trellis-github-token.timer retries every 30 minutes)"
  fi
}

# reload: render, validate and hot-apply the gateway config, with no restart (ADR 0016). Covers agent
# keys, budgets, model prices and routes. The `config:` section (except modelCatalog) and the gateway's
# environment (Telegram token, session key) are read only at startup: if that section changed, say so.
config_section() {
  [[ -r "$1" ]] || return 0
  awk '/^config:/{on=1; next} on && /^[^ #]/{exit} on && !/^  modelCatalog:/ && !/^ *(#|$)/' "$1"
}

cmd_reload() {
  [[ $# -eq 0 ]] || die "usage: trellis reload"
  gw_lock
  if killed; then
    apply_gateway_config
    say "the kill switch is set: installed the deny-all config (trellis resume restores the normal one)"
    return
  fi
  local before
  before=$(config_section "$GW_DIR/config.yaml")
  if gateway_running; then
    apply_gateway_config
    say "gateway config reloaded (keys, budgets, model prices, routes); no restart"
    if [[ "$before" != "$(config_section "$GW_DIR/config.yaml")" ]]; then
      say "the config: section changed, which the gateway reads only at startup: trellis up gateway"
    fi
  else
    apply_gateway_config
    say "the gateway isn't running; the new config is installed for its next start (trellis up gateway)"
  fi
}
