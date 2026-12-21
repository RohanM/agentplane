#!/usr/bin/env bash
# Host check for ADR 0042: runs survive their reader under gVisor (setsid, flock, tail -f --pid). VERIFIED on the host 2026-12-21.
# Run by the operator, as root, from a clone:  sudo tests/run-id-check.sh [--profile P]   (default pi-sealed)
# Spawns a throwaway agent runchk-<id>, makes a few short model calls, destroys the agent on exit.
#   1 reattach   a reader killed after 3 lines; --from 4 gives the rest, --from 1 the whole run, pi ran once
#   2 lost       recreate during a run; the next attach exits 4 and pi isn't restarted
#   3 cancel     --cancel during a run; the waiting reader exits 5, the exit record says cancelled
set -euo pipefail

TRELLIS=${TRELLIS:-/usr/local/sbin/trellis}
profile=pi-sealed
[[ "${1:-}" != --profile ]] || { profile=${2:?--profile needs a name}; shift 2; }
[[ $# -eq 0 ]] || { sed -n '2,7p' "$0" >&2; exit 2; }
[[ $EUID -eq 0 ]] || { echo "run as root: sudo $0" >&2; exit 2; }

TR=(sudo -n -u trellis "$TRELLIS")
# shellcheck disable=SC2032  # in -u trellis, trellis is the user, not this function
trellis() { (cd / && "${TR[@]}" "$@"); }
name=runchk-$(od -An -N3 -tx1 /dev/urandom | tr -d ' \n')
tmp=$(mktemp -d)
FAIL=0
pass() { printf '  \033[32mok\033[0m   %s\n' "$*"; }
fail() { FAIL=$((FAIL + 1)); printf '  \033[31mFAIL\033[0m %s\n' "$*"; }
# check OK_MSG FAIL_MSG COMMAND...: pass or fail on the command's status
check() { local ok=$1 bad=$2; shift 2; if "$@"; then pass "$ok"; else fail "$bad"; fi; }
same() { [[ -s "$1" && "$(cat "$1")" == "$(cat "$2")" ]]; }   # and not empty
last_has() { tail -n 1 "$1" | grep -qF "$2"; }
cleanup() {
  jobs -p | xargs -r kill 2>/dev/null || true
  trellis destroy "$name" >/dev/null 2>&1 || echo "destroy failed: sudo -u trellis trellis destroy $name" >&2
  rm -rf "$tmp"
}
trap cleanup EXIT

# A task that keeps the run going for a known time without depending on how fast the model is.
task() { printf 'Use the bash tool to run exactly this command, then reply "done":\n%s\n' "$1"; }
# run_id ID [--from N]: attach to run ID, giving up after $LIMIT seconds (default 600)
run_id() { (cd / && timeout "${LIMIT:-600}" "${TR[@]}" run "$name" --json --id "$@"); }
count() { grep -c "^{\"type\":\"$1\"" "$2" || true; }
# wait_lines FILE N SECONDS: until FILE has N lines (the run is under way)
wait_lines() { local i; for ((i = 0; i < $3 * 5; i++)); do (( $(wc -l <"$1") >= $2 )) && return 0; sleep 0.2; done; return 1; }

echo "spawning $name ($profile)"
trellis spawn "$profile" "$name" >/dev/null

echo "1 reattach"
# shellcheck disable=SC2016  # the loop runs in the agent's shell
task 'for i in $(seq 1 15); do echo $i; sleep 1; done' | run_id t1 | head -n 3 >"$tmp/part1" || true
LIMIT=300 run_id t1 --from 1 </dev/null >"$tmp/full" && rc=0 || rc=$?
check "attach after the reader died waits for the end, exit 0" "attach --from 1: exit $rc" test "$rc" -eq 0
head -n 3 "$tmp/full" >"$tmp/head3"
check "the first reader's 3 lines are the run's first 3" "the first reader's lines differ from the run's" \
  same "$tmp/head3" "$tmp/part1"
LIMIT=30 run_id t1 --from 4 </dev/null >"$tmp/part2" || true
tail -n +4 "$tmp/full" >"$tmp/rest"
check "--from 4 gives the rest, $(wc -l <"$tmp/part2") lines" "--from 4 differs from the run after line 3" \
  same "$tmp/rest" "$tmp/part2"
records="$(count trellis_run "$tmp/full")/$(count trellis_exit "$tmp/full")"
check "one start, one exit record" "start/exit records: $records" test "$records" = 1/1
check "exit record: code 0" "exit record: $(tail -n 1 "$tmp/full" | cut -c1-120)" \
  last_has "$tmp/full" '"code":0,"cancelled":false'

echo "2 lost"
task 'sleep 120' | run_id t2 >"$tmp/t2" 2>&1 &
if wait_lines "$tmp/t2" 3 120; then
  sleep 3
  trellis recreate "$name" >/dev/null
  LIMIT=60 run_id t2 </dev/null >"$tmp/t2b" 2>&1 && rc=0 || rc=$?
  check "attach after recreate: exit 4 (lost)" "attach after recreate: exit $rc, want 4" test "$rc" -eq 4
  records="$(count trellis_run "$tmp/t2b")/$(count trellis_exit "$tmp/t2b")"
  check "not restarted: one start, no exit record" "t2 start/exit records: $records" test "$records" = 1/0
else
  fail "t2 never started (output: $(head -c 200 "$tmp/t2"))"
fi
wait 2>/dev/null || true

echo "3 cancel"
task 'sleep 120' | run_id t3 >"$tmp/t3" 2>&1 &
reader=$!
if wait_lines "$tmp/t3" 3 120; then
  sleep 3
  start=$SECONDS
  trellis run "$name" --id t3 --cancel && rc=0 || rc=$?
  check "--cancel: exit 0" "--cancel: exit $rc" test "$rc" -eq 0
  wait "$reader" && rc=0 || rc=$?
  check "waiting reader: exit 5 after $((SECONDS - start))s" "waiting reader: exit $rc, want 5" test "$rc" -eq 5
  check "exit record: cancelled" "last line: $(tail -n 1 "$tmp/t3" | cut -c1-120)" last_has "$tmp/t3" '"cancelled":true'
else
  fail "t3 never started (output: $(head -c 200 "$tmp/t3"))"
fi

echo "run log size: $(wc -c <"$tmp/full") bytes, $(wc -l <"$tmp/full") lines for t1 (ADR 0042 TODO 5)"
if (( FAIL == 0 )); then echo "all passed"; else echo "$FAIL failed"; exit 1; fi
