# shellcheck shell=bash
# Sourced by the test stubs. stub_log NAME ARGS...: record one call as NUL-separated argv in
# $STUB_STATE/calls/NNNN.argv (in call order), with the secret-bearing variables the caller passed by
# name in NNNN.env. Never runs anything.
# Stubs run in parallel (agentctl kill-all backgrounds its `sudo systemctl disable` calls), so each call
# claims its number by creating NNNN.argv exclusively (noclobber: O_EXCL), trying the numbers after the
# hint in $STUB_STATE/seq until one is free. Numbers stay 1, 2, 3... without gaps or duplicates: each
# claim is the first free number after one already taken, and a stale or torn hint only costs retries.
# Only bash builtins here (no flock, cat or mkdir per call): the stubs run thousands of times per
# suite, and each process start is slow under gVisor.
set -euo pipefail
: "${STUB_STATE:?the stubs only run under the test harness (STUB_STATE unset)}"
stub_log() {
  local n call v
  [[ -d "$STUB_STATE/calls" ]] || mkdir -p "$STUB_STATE/calls"
  read -r n 2>/dev/null <"$STUB_STATE/seq" && [[ "$n" =~ ^[0-9]+$ ]] || n=0
  set -C
  while :; do
    n=$(( n + 1 ))
    printf -v call '%s/calls/%04d' "$STUB_STATE" "$n"
    if true 2>/dev/null >"$call.argv"; then break; fi
    [[ -e "$call.argv" ]] || { set +C; echo "stub_log: can't create $call.argv" >&2; exit 98; }
  done
  set +C
  echo "$n" >"$STUB_STATE/seq"
  printf '%s\0' "$@" >"$call.argv"
  : >"$call.env"
  for v in CLAUDE_CODE_OAUTH_TOKEN ANTHROPIC_CUSTOM_HEADERS SESSION_KEY TELEGRAM_BOT_TOKEN GH_ENTERPRISE_TOKEN \
           GIT_CONFIG_VALUE_2; do
    if [[ -v $v ]]; then printf '%s=%s\0' "$v" "${!v}" >>"$call.env"; fi
  done
}
