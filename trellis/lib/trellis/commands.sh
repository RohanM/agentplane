# shellcheck shell=bash
# trellis library, sourced by bin/trellis (never run directly). Stack-wide commands: up, down, status, ps (ADR 0014), logs.

# ---------------------------------------------------------------- commands
infra_targets() {
  case "${1:-}" in
    "")               echo resolver gateway ;;
    gateway|resolver) echo "$1" ;;
    *)                valid_name "$1"; die "usage: trellis up|down [gateway|resolver] (an agent: recreate, destroy)" ;;
  esac
}

cmd_up() {
  local targets t
  targets=$(infra_targets "${1:-}")
  [[ " $targets " != *" gateway "* ]] || refuse_if_killed "up gateway"
  for t in $targets; do "up_$t"; done
}

cmd_down() {
  local targets t
  targets=$(infra_targets "${1:-}")
  for t in $targets; do down_one "$t"; say "$t down"; done
}

cmd_status() {
  case "$*" in
    "")     ;;
    --json) status_json; return ;;
    *)      die "usage: trellis status [--json]" ;;
  esac
  kill_banner
  local u
  for u in gateway resolver; do
    printf '%-10s unit %s\n' "$u" "$(systemctl is-active "trellis-$u.service" 2>/dev/null || true)"
  done
  # A setup-token lasts a year and isn't refreshed (ADR 0034); the file's mtime is when it was stored.
  if claude_token_stored && [[ -n "$(find "$CLAUDE_TOKEN_FILE" -mtime +335)" ]]; then
    echo "warning: the Claude token was stored over 335 days ago and expires a year after it was minted:" \
         "bin/claude-token, then trellis up gateway"
  fi
  local t k
  for t in "$AGENTS_DIR"/*/token; do
    [[ -e "$t" ]] || continue
    u=$(basename "$(dirname "$t")")
    k=$(agent_kind "$u")
    printf '%-10s unit %s (%s agent)\n' "$u" "$(systemctl is-active "trellis-$(agent_unit "$u" "$k").service" 2>/dev/null || true)" "$k"
  done
  echo
  docker ps -a --filter label=trellis=1 \
    --format 'table {{.Names}}\t{{.Status}}\t{{.Label "trellis.role"}}{{.Label "trellis.profile"}}'
  echo
  # Never call `docker stats` with an empty list: that shows every container on the host.
  local ids
  mapfile -t ids < <(docker ps -q --filter label=trellis=1)
  if (( ${#ids[@]} == 0 )); then
    echo "no running trellis containers"
    return
  fi
  # A container can stop between `ps` and `stats`; that's not an error here.
  docker stats --no-stream --format 'table {{.Name}}\t{{.MemUsage}}\t{{.CPUPerc}}' "${ids[@]}" 2>/dev/null || true
}

# status --json: the same state for scripts (the broker, ADR 0032), one JSON object built by render.py
# status-json from tab-separated lines. Agents are every name kill-all would find (directories, containers,
# units), so a half-made agent counts as existing. Fails if docker can't be asked: "no agents" must not be
# a guess. No `docker stats`: that's for people (plain status, ps).
status_json() {
  local name kind c prof complete unit running since=-
  killed && since=$(killed_since)
  docker ps -q --filter label=trellis=1 >/dev/null || die "docker can't be asked"
  {
    for name in gateway resolver; do
      printf 'service\t%s\t%s\n' "$name" "$(systemctl is-active "trellis-$name.service" 2>/dev/null || true)"
    done
    while read -r name; do
      [[ "$name" =~ $NAME_RE ]] || continue
      [[ -z "$AS" ]] || as_sees "$name" || continue   # --as: only what the caller may see (ADR 0032)
      kind=$(agent_kind "$name"); c=$(agent_container "$name" "$kind")
      prof=$(cat "$AGENTS_DIR/$name/profile" 2>/dev/null || echo -)
      complete=false; [[ -e "$AGENTS_DIR/$name/token" ]] && complete=true
      if [[ "$kind" == principal ]]; then   # ADR 0040: no container and no unit, ever
        complete=true c="" unit=none running=absent
      else
        unit=$(systemctl is-active "trellis-$(agent_unit "$name" "$kind").service" 2>/dev/null || true)
        running=$(docker inspect -f '{{.State.Running}}' "$c" 2>/dev/null) || running=absent
      fi
      printf 'agent\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\n' "$name" "$kind" "$prof" "$complete" "$unit" "$c" \
        "$running" "$(owner_of "$name")" "$(paste -sd ' ' "$AGENTS_DIR/$name/tags" 2>/dev/null)"
    done < <(kill_agent_names | LC_ALL=C sort -u)
  } | render status-json "$TR_OPT/profiles" "$since"
}

# ps: one row per agent (ADR 0014). Read-only. bash gathers docker's view, the gateway's budget status
# and today's access log; render.py ps joins and prints them. Today = since 00:00 UTC, when the gateway's
# budget windows reset. The admin API listens on localhost inside the gateway container only, so it is
# asked from in there, with a fixed command; a gateway image without curl falls back to the log.
cmd_ps() {
  [[ $# -eq 0 ]] || die "usage: trellis ps"
  kill_banner
  local tmp t name kind c prof running
  tmp_dir; tmp=$TMP_DIR
  : >"$tmp/agents"
  for t in "$AGENTS_DIR"/*/token; do
    [[ -e "$t" ]] || continue
    name=$(basename "$(dirname "$t")")
    kind=$(agent_kind "$name"); c=$(agent_container "$name" "$kind")
    prof=$(cat "$AGENTS_DIR/$name/profile" 2>/dev/null || echo -)
    running=$(docker inspect -f '{{.State.Running}}' "$c" 2>/dev/null || echo false)
    printf '%s\t%s\t%s\t%s\n' "$name" "$kind" "$prof" "$running" >>"$tmp/agents"
  done
  # Never call `docker stats` with an empty list: that shows every container on the host.
  local ids
  mapfile -t ids < <(docker ps -q --filter label=trellis.role=agent)
  : >"$tmp/stats"
  if (( ${#ids[@]} )); then
    docker stats --no-stream --format '{{.Name}}\t{{.CPUPerc}}\t{{.MemUsage}}' "${ids[@]}" >"$tmp/stats" 2>/dev/null || true
  fi
  : >"$tmp/budgets"
  if gateway_running; then
    docker exec tr-gateway curl -fsS -m 5 'http://[::1]:15000/api/budgets/status' >"$tmp/budgets" 2>/dev/null \
      || : >"$tmp/budgets"
  fi
  local midnight started
  midnight=$(date -u +%Y-%m-%dT00:00:00Z)
  started=$(docker inspect -f '{{.State.StartedAt}}' tr-gateway 2>/dev/null || echo -)
  { docker logs --since "$midnight" tr-gateway 2>&1 || true; } \
    | render ps "$tmp/agents" "$tmp/stats" "$tmp/budgets" "$TR_OPT/profiles" "$midnight" "$started"
}

cmd_logs() {
  [[ $# -ge 1 ]] || die "logs needs a target"
  valid_name "$1"
  local follow=()
  [[ "${2:-}" == -f ]] && follow=(-f)
  docker logs --tail 200 "${follow[@]}" "$(container_for "$1")"
}
