# shellcheck shell=bash
# trellis library, sourced by bin/trellis (never run directly). The emergency stop: kill-all and resume (ADR 0023).

# ---------------------------------------------------------------- kill switch
# The kill switch is a file. While it exists:
#   - the gateway config is gateway/deny-all.yaml (no listeners for agents), whatever renders it;
#   - spawn, recreate and `up gateway` are refused; reload installs the deny-all config.
# kill-all sets it, and only `trellis resume` removes it. It survives reboots and gateway restarts, and
# nothing in it comes from an agent: it lives in trellis's home, which no container mounts.
KILL_MARKER=$TR_HOME/killed
DENY_ALL_CONFIG=$TR_OPT/gateway/deny-all.yaml

killed() { [[ -e "$KILL_MARKER" ]]; }

killed_since() {
  local t
  t=$(sed -n 's/^killed_at=\([0-9TZ:-]\{20\}\)$/\1/p' "$KILL_MARKER" 2>/dev/null | head -1)
  echo "${t:-an unknown time}"
}

# kill_banner: one block for status and ps, only while the kill switch is set.
kill_banner() {
  killed || return 0
  echo "*** KILLED since $(killed_since) (trellis kill-all): agents stopped, gateway down with a deny-all config."
  echo "*** spawn, recreate and up gateway are refused. To lift it: trellis resume"
  echo
}

# refuse_if_killed WHAT: die while the kill switch is set.
refuse_if_killed() {
  killed || return 0
  die "the kill switch is set (trellis kill-all, since $(killed_since)): $1 refused until: trellis resume"
}

# kill_targets: names of the running containers kill-all stops (every agent, and the gateway). Fails if
# docker can't be asked. Every docker and systemctl call in kill-all has a timeout: a hung daemon must not
# stop it from getting to the next step.
kill_targets() {
  timeout 15 docker ps --filter label=trellis.role=agent --format '{{.Names}}' || return 1
  timeout 15 docker ps --filter 'name=^tr-gateway$' --format '{{.Names}}' || return 1
}

# kill_agent_names: every agent name kill-all can find, from three places that don't depend on each other
# (or on profiles rendering): agent directories, agent containers, and loaded agent units.
kill_agent_names() {
  local d
  for d in "$AGENTS_DIR"/*/; do [[ -d "$d" ]] && basename "$d"; done
  { docker ps -a --filter label=trellis.role=agent --format '{{.Names}}' 2>/dev/null || true; } \
    | sed -n 's/^\(zc\|pi\)-//p'
  { systemctl list-units --all --plain --no-legend 'trellis-agent@*' 'trellis-pi@*' 2>/dev/null || true; } \
    | awk '{print $1}' | sed -n 's/^trellis-\(agent\|pi\)@\(.*\)\.service$/\2/p'
}

# unit_live UNIT: the unit is enabled, or in any state but inactive (active, activating, auto-restart,
# failed, deactivating).
unit_live() {
  local a
  systemctl is-enabled --quiet "trellis-$1.service" 2>/dev/null && return 0
  a=$(systemctl is-active "trellis-$1.service" 2>/dev/null || true)
  [[ -n "$a" && "$a" != inactive ]]
}

# kill-all: the emergency stop. Order, fastest first:
#   1. set the kill switch, so a spawn or recreate running now refuses to start its agent;
#   2. put the deny-all config in place, so the gateway comes back denying all if anything restarts it;
#   3. `docker kill` every running agent container and the gateway, in one call (no grace period);
#   4. disable and stop their units, in parallel, so systemd doesn't restart them (Restart=on-failure)
#      and they stay down after a reboot;
#   5. check, kill again whatever still runs, and report.
# It keeps going when a step fails, and exits 1 if anything may still be running. Safe to rerun.
# It never takes the gateway-config lock (gw_lock): it must not wait on a hung command. A command holding
# it re-checks the switch after installing a config (kill_switch_wins), and spawn/recreate before starting.
cmd_kill_all() {
  [[ $# -eq 0 ]] || die "usage: trellis kill-all"
  local failed=() tmp
  tmp_dir; tmp=$TMP_DIR

  # 1. The kill switch.
  if killed; then
    say "the kill switch is already set (since $(killed_since)); stopping everything again"
  elif (umask 027; printf 'killed_at=%s\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)" >"$KILL_MARKER.new" \
          && mv -f "$KILL_MARKER.new" "$KILL_MARKER"); then
    say "kill switch set ($KILL_MARKER)"
  else
    failed+=("setting the kill switch $KILL_MARKER (spawn, recreate and up gateway are NOT blocked)")
  fi

  # 2. The deny-all gateway config (the gateway's own directory; it holds the session key too).
  if [[ -d "$GW_DIR" ]]; then
    if cp "$DENY_ALL_CONFIG" "$GW_DIR/config.yaml.deny" && mv -f "$GW_DIR/config.yaml.deny" "$GW_DIR/config.yaml"; then
      say "gateway config: deny-all ($GW_DIR/config.yaml)"
    else
      failed+=("installing the deny-all gateway config in $GW_DIR")
    fi
  fi

  # 3. Kill the containers.
  local out targets=()
  if out=$(kill_targets); then
    read -r -a targets <<<"${out//$'\n'/ }"
    (( ${#targets[@]} )) || say "no agent or gateway container was running"
  else
    failed+=("listing containers (is docker up?)")
  fi
  if (( ${#targets[@]} )); then
    timeout 30 docker kill "${targets[@]}" >/dev/null 2>"$tmp/kill.err" || true
    say "sent SIGKILL to: ${targets[*]}"
  fi

  # 4. Disable and stop the units, all at once: the same `sudo -n systemctl disable --now` as svc_disable,
  # which host/sudoers.d/trellis allows as it is. The unit's ExecStop gives docker stop 20s at most.
  local names=() n k units=() u
  mapfile -t names < <(kill_agent_names | sort -u)
  for n in "${names[@]}"; do
    [[ -n "$n" ]] || continue
    if [[ ! "$n" =~ $NAME_RE ]]; then
      failed+=("agent '$n': not a valid name, so trellis can't stop its unit; stop it by hand")
      continue
    fi
    for k in agent pi; do unit_live "$k@$n" && units+=("$k@$n"); done
  done
  unit_live gateway && units+=(gateway)
  local -A job=()
  for u in "${units[@]}"; do
    timeout 60 sudo -n /usr/bin/systemctl disable --now "trellis-$u.service" >"$tmp/$u.log" 2>&1 &
    job[$u]=$!
  done
  local disabled=()
  for u in "${units[@]}"; do
    if wait "${job[$u]}"; then
      disabled+=("trellis-$u")
    else
      failed+=("unit trellis-$u.service didn't stop: $(tail -n 1 "$tmp/$u.log")")
    fi
  done
  if (( ${#disabled[@]} )); then say "units disabled and stopped: ${disabled[*]}"; else say "no unit to stop"; fi

  # 5. Check. A unit that was mid-restart could have started its container again before its stop landed.
  local still=()
  if out=$(kill_targets) && [[ -n "$out" ]]; then
    read -r -a still <<<"${out//$'\n'/ }"
    say "still running, killing again: ${still[*]}"
    timeout 30 docker kill "${still[@]}" >/dev/null 2>>"$tmp/kill.err" || true
    sleep 1
    still=()
    if out=$(kill_targets); then
      [[ -z "$out" ]] || read -r -a still <<<"${out//$'\n'/ }"
    else
      failed+=("checking for running containers (is docker up?)")
    fi
  fi
  for n in "${still[@]}"; do failed+=("container $n is still running: $(grep -m1 -F "$n" "$tmp/kill.err" || true)"); done
  local a
  for u in "${units[@]}"; do
    a=$(systemctl is-active "trellis-$u.service" 2>/dev/null || true)
    case "$a" in active|activating|reloading|deactivating) failed+=("unit trellis-$u.service is $a") ;; esac
  done

  # Record which agents were stopped, for resume to list (the first kill-all's time stays).
  if killed; then
    local -A seen=()
    for n in "${targets[@]}" "${disabled[@]}"; do
      [[ "$n" =~ ^(zc-|pi-|trellis-agent@|trellis-pi@)(.+)$ ]] && seen[${BASH_REMATCH[2]}]=1
    done
    for n in "${!seen[@]}"; do
      grep -qxF "stopped=$n" "$KILL_MARKER" || printf 'stopped=%s\n' "$n" >>"$KILL_MARKER"
    done
  fi

  if (( ${#failed[@]} )); then
    echo "trellis: kill-all: NOT everything is confirmed stopped:" >&2
    printf '  - %s\n' "${failed[@]}" >&2
    echo "trellis: rerun trellis kill-all; if that fails too, as root: systemctl stop 'trellis-agent@*' 'trellis-pi@*' trellis-gateway; then docker kill what still runs" >&2
    exit 1
  fi
  say "KILLED: no agent or gateway container is running, and the gateway's config is deny-all."
  say "spawn, recreate and up gateway are refused until: trellis resume"
}

# resume: lift the kill switch and start the gateway with its normal config. Agents stay stopped: start
# each one deliberately with `trellis recreate <agent>`.
RESUMING=0
resume_failed() {
  (( RESUMING )) || return 0
  echo "trellis: the kill switch is lifted, but the gateway didn't start (see above). Agents are still" \
       "stopped. Fix the cause, then: trellis up gateway" >&2
}

cmd_resume() {
  [[ $# -eq 0 ]] || die "usage: trellis resume"
  if ! killed; then
    say "the kill switch isn't set; nothing to resume"
    return 0
  fi
  gw_lock   # from the render check to the new gateway (review F8)
  # The normal config must render (profiles, tokens, prices) before the switch is lifted, with every
  # agent in it: render.py skips an agent directory it can't use (review F12; `render: skipping` lines),
  # which other commands accept, but resume is a deliberate step and refuses. Its other warnings (no Claude
  # token, a git grant GITHUB_REPOS doesn't map) leave every agent in, and are passed on.
  local warnings
  tmp_dir
  if ! render_normal_gateway_config >/dev/null 2>"$TMP_DIR/warnings"; then
    warnings=$(<"$TMP_DIR/warnings")
    printf '%s\n' "$warnings" >&2
    die "the gateway config doesn't render (above); still killed. Fix it, then rerun: trellis resume"
  fi
  warnings=$(<"$TMP_DIR/warnings")
  [[ -z "$warnings" ]] || printf '%s\n' "$warnings" >&2
  if grep -q '^render: skipping ' <<<"$warnings"; then
    die "the gateway config would leave out an agent (above); still killed. Fix it or destroy it, then rerun: trellis resume"
  fi
  local since stopped=() n
  since=$(killed_since)
  mapfile -t stopped < <(sed -n 's/^stopped=\([a-z][a-z0-9-]\{0,30\}\)$/\1/p' "$KILL_MARKER" | sort -u)
  rm -f "$KILL_MARKER"
  say "kill switch lifted (it was set at $since)"
  RESUMING=1
  up_gateway
  RESUMING=0
  local left=()
  for n in "${stopped[@]}"; do [[ -e "$AGENTS_DIR/$n/token" ]] && left+=("$n"); done
  if (( ${#left[@]} )); then
    say "agents stay stopped. Start each one deliberately:"
    printf '  trellis recreate %s\n' "${left[@]}"
  fi
}
