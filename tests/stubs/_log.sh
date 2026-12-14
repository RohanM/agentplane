# shellcheck shell=bash
# Sourced by the test stubs. stub_log NAME ARGS...: record one call as NUL-separated argv in
# $STUB_STATE/calls/NNNN.argv (in call order), with the secret-bearing variables the caller passed by
# name in NNNN.env. Never runs anything.
set -euo pipefail
: "${STUB_STATE:?the stubs only run under the test harness (STUB_STATE unset)}"
# Stubs run in parallel (agentctl kill-all backgrounds its `sudo systemctl disable` calls), so taking a
# number and writing its record happen under a lock. Without it two calls share a number: one record
# overwrites the other, and a reader of seq mid-write starts again from 1.
stub_log() {
  local n call v lock
  mkdir -p "$STUB_STATE/calls"
  exec {lock}>"$STUB_STATE/calls.lock"
  flock "$lock"
  n=$(( $(cat "$STUB_STATE/seq" 2>/dev/null || echo 0) + 1 ))
  echo "$n" >"$STUB_STATE/seq"
  call=$STUB_STATE/calls/$(printf '%04d' "$n")
  printf '%s\0' "$@" >"$call.argv"
  : >"$call.env"
  for v in CLAUDE_CODE_OAUTH_TOKEN ANTHROPIC_CUSTOM_HEADERS SESSION_KEY TELEGRAM_BOT_TOKEN; do
    if [[ -v $v ]]; then printf '%s=%s\0' "$v" "${!v}" >>"$call.env"; fi
  done
  exec {lock}>&-
}
