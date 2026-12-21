# shellcheck shell=bash
# trellis library, sourced by bin/trellis (never run directly). ADR 0032's policy: owners, grants and
# limits, checked for `trellis --as <agent> <command>`, the broker's calls on an agent's behalf. Without
# --as the caller is the operator, who is never refused.

AS=""   # the calling agent (--as), or empty for the operator

# The owner record, $AGENTS_DIR/<name>/owner: the agent that spawned it, or `operator` (a reserved name).
# An agent without one (spawned before owners were recorded) or with an unusable one is the operator's.
# Agent directories aren't mounted into any container, so no agent can change an owner or a mark.
OWNER=operator   # what spawn records; as_spawn sets the caller

owner_of() {
  local o=""
  [[ -r "$AGENTS_DIR/$1/owner" ]] && o=$(<"$AGENTS_DIR/$1/owner")
  if [[ "$o" =~ $NAME_RE ]]; then echo "$o"; else echo operator; fi
}

# owners NAME: NAME's owner, that one's owner, and so on, up to the operator (not printed). An agent's
# name is its owner's plus a suffix, so a chain is at most 15 long; 32 bounds a damaged record.
owners() {
  local n=$1 i
  for (( i = 0; i < 32; i++ )); do
    n=$(owner_of "$n")
    [[ "$n" != operator ]] || return 0
    echo "$n"
  done
}

# children NAME: the agents NAME owns directly, finished or not (a spawn that failed part-way counts until
# it is destroyed).
children() {
  local f n
  for f in "$AGENTS_DIR"/*/owner; do
    n=${f%/owner}; n=${n##*/}
    if [[ -r "$f" && "$n" =~ $NAME_RE && "$(<"$f")" == "$1" ]]; then echo "$n"; fi
  done
}

# refuse MESSAGE: a policy refusal, exit 3, so that the broker can tell it from a failure.
refuse() { echo "trellis: refused: $*" >&2; exit 3; }

AS_PROFILE="" AS_SPAWN_MAX=0 AS_NOTIFY=false AS_SPAWN=() AS_CONTROL=()

# as_command CMD ARGS...: CMD for agent $AS, if its grants and what it owns allow it.
as_command() {
  local cmd=$1; shift
  valid_name "$AS"; reserved_name "$AS"
  case "$cmd" in
    spawn|run|status|destroy|bundle-in|bundle-out|notify) ;;
    *) refuse "$cmd isn't allowed with --as (only spawn, run, status, destroy, bundle-in, bundle-out, notify)" ;;
  esac
  if killed; then refuse "the kill switch is set (trellis kill-all, since $(killed_since))"; fi
  local dir=$AGENTS_DIR/$AS
  # An agent, or a principal (ADR 0040): an identity with a profile and no container or token.
  [[ ( -e "$dir/token" || -e "$dir/principal" ) && -r "$dir/profile" ]] || refuse "no such agent: $AS"
  AS_PROFILE=$(<"$dir/profile")
  [[ "$AS_PROFILE" =~ $NAME_RE && -f "$TR_OPT/profiles/$AS_PROFILE.yaml" ]] \
    || refuse "the profile of $AS ($AS_PROFILE) isn't installed"
  if as_doomed "$AS"; then refuse "$AS is being destroyed, or an agent that owns it is"; fi
  load_profile "$AS_PROFILE"
  AS_SPAWN_MAX=${P[spawn_max]} AS_NOTIFY=${P[notify]}
  read -ra AS_SPAWN <<<"${P[spawn]}"
  read -ra AS_CONTROL <<<"${P[control]}"   # read: no pathname expansion of a trailing *
  case "$cmd" in
    spawn)      as_spawn "$@" ;;
    status)     [[ "$*" == --json ]] || die "usage: trellis --as <agent> status --json"; status_json ;;
    run)        as_control "${1:-}"; cmd_run "$@" ;;
    destroy)    as_control "${1:-}"; cmd_destroy "$@" ;;
    bundle-in)  as_control "${1:-}" self; cmd_bundle_in "$@" ;;
    bundle-out) as_control "${1:-}" self; cmd_bundle_out "$@" ;;
    notify)     [[ "$AS_NOTIFY" == true ]] || refuse "$AS has no notify grant"
                NOTIFY_FROM=$AS cmd_notify "$@" ;;
  esac
}

# as_doomed NAME: NAME, or an agent that owns it, is marked as being destroyed (destroy marks a whole tree
# before it removes anything).
as_doomed() {
  local n
  for n in "$1" $(owners "$1"); do
    [[ ! -e "$AGENTS_DIR/$n/destroying" ]] || return 0
  done
  return 1
}

# as_owns NAME: $AS owns NAME, at any depth.
as_owns() {
  local o
  while read -r o; do [[ "$o" != "$AS" ]] || return 0; done < <(owners "$1")
  return 1
}

# as_named NAME: one of $AS's control grants names NAME.
as_named() {
  local p
  for p in "${AS_CONTROL[@]}"; do
    # shellcheck disable=SC2053  # a pattern: a name, or a prefix ending in * (render.py checks it)
    [[ "$1" != $p ]] || return 0
  done
  return 1
}

# as_sees NAME: what status --json shows $AS: itself, what it owns, and what its control grants name.
as_sees() { [[ "$1" == "$AS" ]] || as_owns "$1" || as_named "$1"; }

# as_control TARGET [self]: refuse unless $AS controls TARGET: owns it, or names it in a control grant and
# its profile dominates TARGET's (checked now, against TARGET's profile). `self`: $AS itself passes too.
as_control() {
  local t=$1 prof why
  valid_name "$t"; reserved_name "$t"
  if [[ "${2:-}" == self && "$t" == "$AS" ]] || as_owns "$t"; then return 0; fi
  as_named "$t" || refuse "$AS doesn't control $t (an agent controls what it owns, and what its control grants name)"
  prof=$(cat "$AGENTS_DIR/$t/profile" 2>/dev/null) || prof=""
  [[ "$prof" =~ $NAME_RE && -f "$TR_OPT/profiles/$prof.yaml" ]] || refuse "$t has no installed profile to check $AS's control grant against"
  why=$(render dominates "$TR_OPT/profiles/$AS_PROFILE.yaml" "$TR_OPT/profiles/$prof.yaml" 2>&1) \
    || refuse "$AS's control grant names $t, but ${why#render: } (ADR 0032)"
}

# spawn_lock: one --as spawn at a time, from its counts until trellis exits, so two can't both pass
# spawn_max or MAX_AGENTS. Taken before any agent lock; the operator's spawns don't take it.
spawn_lock() {
  local fd f=$TR_HOME/spawn.lock
  exec {fd}>>"$f" || die "can't open the lock file $f"
  flock -w 300 "$fd" || die "another agent's spawn has held $f for 5 minutes; see: ps -u trellis -f"
}

# as_spawn PROFILE SUFFIX [--tag KEY VALUE]...: spawn <caller>-<suffix> from a profile in the caller's
# grants.spawn, owned by the caller, with the caller's tags and these (ADR 0041). stdout: the new agent's name
# alone; everything else goes to stderr.
as_spawn() {
  [[ $# -ge 2 ]] || die "usage: trellis --as <agent> spawn <profile> <suffix> [--tag <key> <value>]..."
  local profile=$1 name=$AS-$2 c now list=() live
  local -a kids
  valid_name "$profile"
  [[ "$2" =~ ^[a-z0-9][a-z0-9-]*$ ]] || die "invalid name suffix: $2"
  (( ${#name} <= 31 )) || die "$name is over 31 characters: give a shorter suffix"
  [[ " ${AS_SPAWN[*]} " == *" $profile "* ]] || refuse "$AS may not spawn $profile (its grants.spawn: ${AS_SPAWN[*]:-none})"
  spawn_lock
  agent_lock "$AS"   # a destroy of $AS holds it, and waits for nothing: no child appears while it runs
  if as_doomed "$AS"; then refuse "$AS is being destroyed, or an agent that owns it is"; fi
  mapfile -t kids < <(children "$AS")
  if (( ${#kids[@]} >= AS_SPAWN_MAX )); then
    now=$(date +%s)
    for c in "${kids[@]}"; do list+=("$c ($(( (now - $(stat -c %Y "$AGENTS_DIR/$c/owner")) / 60 )) min old)"); done
    refuse "$AS already owns $AS_SPAWN_MAX live agents, its grants.spawn_max: ${list[*]}; destroy one first"
  fi
  load_site
  [[ "${MAX_AGENTS:-}" =~ ^[1-9][0-9]{0,2}$ ]] \
    || die "MAX_AGENTS in $TR_ETC/site.env must be a number from 1 to 999 (see site.example/site.env)"
  live=$(find "$AGENTS_DIR" -mindepth 2 -maxdepth 2 -name profile | wc -l)
  (( live < MAX_AGENTS )) || refuse "the host has $live live agents, and MAX_AGENTS (site.env) is $MAX_AGENTS"
  OWNER=$AS
  cmd_spawn "$profile" "$name" "${@:3}" >&2
  echo "$name"
}
