# shellcheck shell=bash
# agentctl library, sourced by bin/agentctl (never run directly). notify: a short message to the operator's
# Telegram chat, through the gateway (ADR 0029). Generic: it knows nothing about tasks or issues.
#
# The bot token stays in the gateway (ADR 0007): agentctl never reads it for this. It sends the message from
# inside the gateway's container to the gateway's own notify listener (127.0.0.1:4101), with a key only
# agentctl holds. The gateway checks the request (sendMessage only, the site's chat only, plain text, no
# other field) and swaps in the token. Agents can't reach that listener (the firewall allows them 3000, 4000,
# 4100 and 4200 on the gateway) and don't have the key.

# agentctl's key for the notify listener: gateway state like the session key, generated once. The gateway
# config holds it (as it holds every agent's token); no container is given this file.
NOTIFY_KEY=$GW_DIR/notify_key
ensure_notify_key() {
  [[ -s "$NOTIFY_KEY" ]] && return 0
  install -d -m 0700 "$GW_DIR"
  (umask 077; od -An -N32 -tx1 /dev/urandom | tr -d ' \n' >"$NOTIFY_KEY.tmp" && mv -f "$NOTIFY_KEY.tmp" "$NOTIFY_KEY")
}

# The fixed command run in the gateway's container: the key is the first line of stdin, the JSON body the
# rest (never a command line on the host; inside the gateway's sandbox only the gateway sees curl's argv).
# shellcheck disable=SC2016  # expanded by the container's sh, not here
NOTIFY_SH='IFS= read -r k && exec curl -fsS -m 20 -o /dev/null -H "x-agentplane-notify: $k" -H "content-type: application/json" --data-binary @- http://127.0.0.1:4101/sendMessage'

# NOTIFY_FROM: the calling agent, for agentctl --as (ADR 0032). Its name goes before the message, so a
# message from an agent can't pass for one from the operator's own tools.
NOTIFY_FROM=""
cmd_notify() {
  [[ $# -eq 0 ]] || die "usage: agentctl notify < message"
  [[ ! -t 0 ]] || die "give the message on stdin: echo 'text' | agentctl notify"
  refuse_if_killed "notify"   # the gateway is down and deny-all anyway (ADR 0023)
  load_site
  gateway_running || die "the gateway isn't running (agentctl up gateway)"
  [[ -s "$NOTIFY_KEY" ]] || die "no notify key yet: agentctl reload (or up gateway) creates it and gives it to the gateway"
  local tmp
  tmp_dir; tmp=$TMP_DIR/request
  { cat "$NOTIFY_KEY"; echo; } >"$tmp"
  { [[ -z "$NOTIFY_FROM" ]] || printf '%s: ' "$NOTIFY_FROM"; cat; } \
    | render notify-body "${TELEGRAM_USER_ID:-}" >>"$tmp" || die "message refused (above); nothing sent"
  timeout 30 docker exec -i ap-gateway sh -c "$NOTIFY_SH" <"$tmp" \
    || die "sending failed (the gateway refused it, or Telegram didn't answer): agentctl logs gateway"
  say "notified"
}
