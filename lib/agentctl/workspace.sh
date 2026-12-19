# shellcheck shell=bash
# agentctl library, sourced by bin/agentctl (never run directly). Working with a running agent: attach, run, push, pull (ADR 0013), diag.

# a terminfo entry for TERM, and the image (Debian bookworm) has only the common ones (no xterm-ghostty,
# xterm-kitty, ...), so any other TERM becomes xterm-256color, which those terminals also speak.
cmd_attach() {
  [[ $# -eq 1 ]] || die "usage: agentctl attach <agent>"
  valid_name "$1"; reserved_name "$1"
  [[ "$(agent_kind "$1")" == pi ]] || die "attach works only for pi agents ($1 isn't one)"
  [[ -t 0 && -t 1 ]] || die "attach needs a terminal"
  [[ "$(docker inspect -f '{{.State.Running}}' "pi-$1" 2>/dev/null)" == true ]] || die "pi-$1 isn't running"
  local term=xterm-256color
  case "${TERM:-}" in xterm|xterm-256color|screen|screen-256color|tmux|tmux-256color|linux) term=$TERM ;; esac
  exec docker exec -it -e "TERM=$term" "pi-$1" tmux attach -t main
}

# run <agent> [--json] [--in <repo>]: a one-shot pi task in the agent's container. The task is read from
# stdin (data, never arguments); pi saves it as a session, which `attach` can open later (/resume).
# --in <repo> starts pi in /workspace/<repo> (a validated name, e.g. a repo sent with bundle-in) instead of
# /workspace: pi loads CLAUDE.md only from its working directory and the ones above it (ADR 0021, 0026).
cmd_run() {
  local usage="usage: agentctl run <agent> [--json] [--in <repo>] < task.md"
  [[ $# -ge 1 && $# -le 4 ]] || die "$usage"
  local name=$1 mode=(--print) repo="" wd=()
  shift
  while (( $# )); do
    case "$1" in
      --json) mode=(--mode json) ;;
      --in)   [[ $# -ge 2 ]] || die "$usage"; repo=$2; shift ;;
      *)      die "unknown option: $1" ;;
    esac
    shift
  done
  valid_name "$name"; reserved_name "$name"
  [[ -z "$repo" ]] || valid_name "$repo"
  [[ "$(agent_kind "$name")" == pi ]] || die "run works only for pi agents ($name isn't one)"
  [[ ! -t 0 ]] || die "give the task on stdin: agentctl run $name < task.md"
  [[ "$(docker inspect -f '{{.State.Running}}' "pi-$name" 2>/dev/null)" == true ]] || die "pi-$name isn't running"
  if [[ -n "$repo" ]]; then
    docker exec "pi-$name" test -d "/workspace/$repo" </dev/null \
      || die "pi-$name has no /workspace/$repo (send it first: agentctl bundle-in $name $repo)"
    wd=(-w "/workspace/$repo")
  fi
  exec docker exec -i "${wd[@]}" "pi-$name" agentplane-pi "${mode[@]}"
}

# push/pull <agent>: move files into and out of an agent's /workspace as a gzipped tar on stdin/stdout
# (ADR 0013). tar runs inside the agent's own container, as its own uid: the workspace belongs to uid
# 10001 and is unreadable to agentplane. Fixed paths and flags; only the validated name reaches docker.
running_agent() {
  valid_name "$1"; reserved_name "$1"
  local c; c=$(agent_container "$1" "$(agent_kind "$1")")
  [[ "$(docker inspect -f '{{.State.Running}}' "$c" 2>/dev/null)" == true ]] || die "$c isn't running"
  echo "$c"
}

# push: the operator's archive, unpacked over /workspace (existing files with the same paths are
# replaced). GNU tar already refuses absolute paths and `..`; --no-same-owner/--no-same-permissions:
# everything belongs to the agent's uid and gets its umask.
cmd_push() {
  [[ $# -eq 1 ]] || die "usage: agentctl push <agent> < files.tgz"
  [[ ! -t 0 ]] || die "give the archive on stdin: agentctl push $1 < files.tgz"
  local c; c=$(running_agent "$1")
  docker exec -i "$c" tar -xzf - --no-same-owner --no-same-permissions -C /workspace \
    || die "unpacking into $c:/workspace failed (is stdin a .tgz?)"
  say "unpacked into $c:/workspace"
}

# pull: everything in /workspace. The archive is the agent's output: untrusted (ADR 0013). Unpack it
# into an empty directory, and never run git inside a repo from it (.git/config can run code).
cmd_pull() {
  [[ $# -eq 1 ]] || die "usage: agentctl pull <agent> > files.tgz"
  [[ ! -t 1 ]] || die "redirect the archive to a file: agentctl pull $1 > files.tgz"
  local c; c=$(running_agent "$1")
  docker exec "$c" tar -czf - -C /workspace . || die "archiving $c:/workspace failed"
  echo "agentctl: untrusted agent output: unpack into an empty directory; don't run git in it (ADR 0013)" >&2
}

# diag <agent>: fixed, read-only connectivity checks from inside the agent's container (no arguments
# reach docker beyond the validated name). Shows what the agent sees: DNS config, lookups, gateway ports.
cmd_diag() {
  [[ $# -eq 1 ]] || die "usage: agentctl diag <agent>"
  valid_name "$1"; reserved_name "$1"
  docker exec "$(agent_container "$1" "$(agent_kind "$1")")" sh -c '
    echo "== /etc/resolv.conf"; grep -v "^#" /etc/resolv.conf | grep .
    echo "== /etc/hosts (gateway)"; grep -w gateway /etc/hosts || echo "(none)"
    for h in gateway api.telegram.org; do
      if getent hosts "$h" >/dev/null; then echo "lookup $h: ok ($(getent hosts "$h" | cut -d" " -f1))"
      else echo "lookup $h: FAILED"; fi
    done
    for p in 4000 4100 3000; do
      echo "gateway:$p -> HTTP $(curl -s -m5 -o /dev/null -w "%{http_code}" "http://gateway:$p/")"
    done
    echo "gateway:4200 -> HTTP $(curl -sk -m5 -o /dev/null -w "%{http_code}" "https://gateway:4200/") (TLS; 401 without a git grant)"'
}
