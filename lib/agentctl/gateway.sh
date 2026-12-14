# shellcheck shell=bash
# agentctl library, sourced by bin/agentctl (never run directly). The gateway: config rendering and hot apply, container, reload (ADR 0003, 0016).

# ---------------------------------------------------------------- gateway
# Keys for every agent with a token under $AGENTS_DIR; MCP rules stay [] until MCP backends exist.
# While the kill switch is set, the deny-all config instead (ADR 0023).
render_gateway_config() {
  if killed; then cat "$DENY_ALL_CONFIG"; return; fi
  render gateway "$AP_OPT/gateway/config.template.yaml" "$AGENTS_DIR" "$AP_OPT/profiles"
}

gateway_running() { [[ "$(docker inspect -f '{{.State.Running}}' ap-gateway 2>/dev/null)" == true ]]; }

# The gateway's DNS. Docker's embedded DNS (127.0.0.11) doesn't work under runsc (see the agents section),
# so the gateway gets its own resolv.conf: the resolver on ap-web first (its lookups are logged and
# filtered like the agents'; the firewall already allows ap-web -> resolver:53), then 1.1.1.1 via
# ap-egress, so a resolver outage doesn't take down every agent's model and Telegram access.
GW_RESOLV=$AP_HOME/gateway.resolv.conf
write_gw_resolv() {
  load_site
  (umask 022; printf 'nameserver %s\nnameserver 1.1.1.1\noptions ndots:0 timeout:2 attempts:2\n' \
     "$AP_WEB_RESOLVER_IP" >"$GW_RESOLV")
}

# apply_gateway_config [--no-reload]: render and validate the gateway config, then install it.
# A running gateway reloads config.yaml when it changes, but under runsc it only notices changes made
# inside its sandbox: a file replaced from the host goes unseen (found 2026-12-13; the same swap reloads
# natively). So for a running gateway the validated file is written from inside the container, and the
# reload is confirmed from its log. --no-reload: just install the file (the caller recreates the gateway).
apply_gateway_config() {
  install -d -m 0700 "$GW_DIR"
  write_gw_resolv
  render_gateway_config >"$GW_DIR/config.yaml.new" || die "rendering the gateway config failed"
  gw_docker run --rm --network none --entrypoint agentgateway "$GW_IMAGE" -f /data/config.yaml.new \
    --validate-only >/dev/null || die "gateway config failed validation (see above)"
  if [[ "${1:-}" == --no-reload ]] || ! gateway_running; then
    mv "$GW_DIR/config.yaml.new" "$GW_DIR/config.yaml"
    return
  fi
  local since
  since=$(date -u +%Y-%m-%dT%H:%M:%S.%NZ)
  docker exec -i ap-gateway sh -c 'cat >/data/config.yaml.tmp && mv -f /data/config.yaml.tmp /data/config.yaml' \
    <"$GW_DIR/config.yaml.new"
  rm -f "$GW_DIR/config.yaml.new"
  for _ in {1..20}; do
    docker logs --since "$since" ap-gateway 2>&1 | grep -q 'loaded config from' && return 0
    sleep 0.5
  done
  die "the gateway didn't reload its config within 10s; restart it: agentctl up gateway"
}

# gw_docker run|create ARGS...: docker with the gateway's hardening, mounts and secret env. Secret values
# pass through this process's environment (-e NAME), never on a command line or in a file.
gw_docker() {
  local verb=$1; shift
  SESSION_KEY=$(<"$GW_DIR/session_key") TELEGRAM_BOT_TOKEN=$(<"$SECRETS/telegram_bot_token") \
  docker "$verb" "${BASE_FLAGS[@]}" --user "$INFRA_USER" \
    -e SESSION_KEY -e TELEGRAM_BOT_TOKEN \
    -v "$GW_DIR:/data" \
    -v "$GW_RESOLV:/etc/resolv.conf:ro" \
    -v "$SECRETS/opencode_go_api_key:/run/secrets/opencode_go_api_key:ro" \
    "$@"
}

up_gateway() {
  refuse_if_killed "up gateway"
  load_site
  local s missing=()
  for s in "${GW_SECRETS[@]}"; do [[ -s "$SECRETS/$s" ]] || missing+=("$s"); done
  (( ${#missing[@]} == 0 )) || die "missing in $SECRETS: ${missing[*]} (see site.example/secrets.README)"
  ensure_image "$GW_IMAGE" gateway "BASE_IMAGE=$BASE_IMAGE" "AGENTGATEWAY_VERSION=$AGENTGATEWAY_VERSION" \
    "AGENTGATEWAY_ASSET=$AGENTGATEWAY_ASSET" "AGENTGATEWAY_SHA256=$AGENTGATEWAY_SHA256"
  install -d -m 0700 "$GW_DIR"
  # The gateway's session key is its own state, not a provider secret: generated once, kept here.
  [[ -s "$GW_DIR/session_key" ]] || (umask 077; od -An -N32 -tx1 /dev/urandom | tr -d ' \n' >"$GW_DIR/session_key")
  apply_gateway_config --no-reload
  down_one gateway
  gw_docker create --name ap-gateway --label agentplane.role=gateway --memory 256m --pids-limit 256 \
    --network "name=ap-egress,gw-priority=100" \
    --network "name=ap-web,ip=$AP_WEB_GATEWAY_IP,alias=gateway" \
    --network "name=ap-sealed,ip=$AP_SEALED_GATEWAY_IP,alias=gateway" \
    --network "name=ap-mcp,alias=gateway" \
    "$GW_IMAGE" >/dev/null
  svc_enable gateway
  # Agents keep running across this: their units only Want= the gateway's (ADR 0016), and the new gateway
  # has the same addresses. Calls made while it was down failed; agents retry or report the error.
  say "gateway up ($AP_WEB_GATEWAY_IP on ap-web, $AP_SEALED_GATEWAY_IP on ap-sealed)"
}

# reload: render, validate and hot-apply the gateway config, with no restart (ADR 0016). Covers agent
# keys, budgets, model prices and routes. The `config:` section (except modelCatalog) and the gateway's
# environment (Telegram token, session key) are read only at startup: if that section changed, say so.
config_section() {
  [[ -r "$1" ]] || return 0
  awk '/^config:/{on=1; next} on && /^[^ #]/{exit} on && !/^  modelCatalog:/ && !/^ *(#|$)/' "$1"
}

cmd_reload() {
  [[ $# -eq 0 ]] || die "usage: agentctl reload"
  if killed; then
    apply_gateway_config
    say "the kill switch is set: installed the deny-all config (agentctl resume restores the normal one)"
    return
  fi
  local before
  before=$(config_section "$GW_DIR/config.yaml")
  if gateway_running; then
    apply_gateway_config
    say "gateway config reloaded (keys, budgets, model prices, routes); no restart"
    if [[ "$before" != "$(config_section "$GW_DIR/config.yaml")" ]]; then
      say "the config: section changed, which the gateway reads only at startup: agentctl up gateway"
    fi
  else
    apply_gateway_config
    say "the gateway isn't running; the new config is installed for its next start (agentctl up gateway)"
  fi
}
