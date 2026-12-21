# shellcheck shell=bash
# trellis library, sourced by bin/trellis (never run directly). Agent lifecycle: spawn, recreate (ADR 0019), destroy.

# agent_lock NAME: take the agent's lock, held until this trellis exits, or refuse at once if another
# trellis holds it. spawn, recreate and destroy take it before they look at the agent's files, so two of
# them can't interleave on one agent (two spawns of one name could leave the first agent registered with the
# second's key). destroy also takes the lock of each agent it cascades to, and an --as spawn the caller's
# (ADR 0032). The lock file sits beside the agent's directory, which destroy removes (a lock on a deleted
# file locks nothing), and is never removed; render.py and kill-all look only at directories. Taken before
# gw_lock, never while holding it, so the two can't deadlock. kill-all never takes it (ADR 0023).
agent_lock() {
  local fd f=$AGENTS_DIR/.$1.lock
  exec {fd}>>"$f" || die "can't open the lock file $f"
  flock -n "$fd" || die "another trellis command (spawn, recreate or destroy) is working on agent $1; retry when it has finished"
}

# principal add NAME PROFILE: an identity that holds a profile's grants for trellis --as, with no container,
# token or gateway key (ADR 0040). Tendril acts as one: it spawns gardeners as NAME, which own their
# sprouts, so everything it starts is named NAME-... and its sudoers rule can be limited to that prefix. A
# principal can't call an LLM or MCP, and only the operator makes one. trellis destroy NAME removes it,
# and everything it owns.
cmd_principal() {
  [[ $# -eq 3 && "$1" == add ]] || die "usage: trellis principal add <name> <profile>"
  local name=$2 profile=$3 dir=$AGENTS_DIR/$2 k
  valid_name "$name"; reserved_name "$name"; valid_profile "$profile"
  load_profile "$profile"   # refuses a bad profile, and one whose spawn grant names a profile it doesn't dominate
  agent_lock "$name"
  [[ ! ( -e "$dir" || -L "$dir" ) ]] || die "$name already exists (an agent, a principal, or one's leftovers)"
  for k in zeroclaw pi; do
    ! docker container inspect "$(agent_container "$name" "$k")" >/dev/null 2>&1 || die "$name already exists (a container)"
  done
  install -d -m 0750 "$dir"
  printf '%s\n' "$profile" >"$dir/profile"
  printf '%s\n' operator >"$dir/owner"
  : >"$dir/principal"
  say "principal $name added, with the grants of profile $profile"
}

SPAWNING=""
# A spawn that fails after its token is in place may have registered the agent's key at the gateway (a
# reload that timed out may still have happened). destroy revokes it in every case (review F15).
spawn_failed() {
  [[ -n "$SPAWNING" ]] || return 0
  local registered=""
  [[ -e "$AGENTS_DIR/$SPAWNING/token" ]] && registered=" Its gateway key may be registered; destroy revokes it."
  echo "trellis: spawn of $SPAWNING failed part-way; clean up with: trellis destroy $SPAWNING.$registered" >&2
}

# Tags (ADR 0041): key/value pairs on an agent, for Tendril to find a goal's agents and add up its cost. Kept in
# the agent's directory as KEY=VALUE lines, in the gateway key's metadata (so the access log carries them with
# each LLM call's cost) and in status --json. An agent spawned by an agent inherits its owner's tags; a tag
# given at spawn overrides an inherited one with the same key.
TAG_KEY_RE='^[a-z][a-z0-9_-]{0,31}$'
TAG_VALUE_RE='^[A-Za-z0-9._-]{1,64}$'
MAX_TAGS=8
declare -A TAGS=()
# spawn_tags ARGS...: --tag KEY VALUE, repeated, into TAGS, over the owner's ($OWNER) tags. Dies on anything
# else, before anything is done.
spawn_tags() {
  local -A given=()
  local k v line
  while (( $# )); do
    [[ "$1" == --tag && $# -ge 3 ]] || die "usage: trellis spawn <profile> [name] [--tag <key> <value>]... (unexpected: $1)"
    [[ "$2" =~ $TAG_KEY_RE ]] || die "invalid tag key: $2 (a lowercase letter, then up to 31 of a-z 0-9 _ -)"
    [[ "$3" =~ $TAG_VALUE_RE ]] || die "invalid tag value for $2: $3 (1 to 64 of A-Z a-z 0-9 . _ -)"
    [[ ! -v "given[$2]" ]] || die "tag $2 given twice"
    given[$2]=$3
    shift 3
  done
  if [[ "$OWNER" != operator && -r "$AGENTS_DIR/$OWNER/tags" ]]; then
    while IFS= read -r line; do
      k=${line%%=*} v=${line#*=}
      [[ "$k" =~ $TAG_KEY_RE && "$v" =~ $TAG_VALUE_RE ]] && TAGS[$k]=$v
    done <"$AGENTS_DIR/$OWNER/tags"
  fi
  for k in "${!given[@]}"; do TAGS[$k]=${given[$k]}; done
  (( ${#TAGS[@]} <= MAX_TAGS )) || die "${#TAGS[@]} tags, inherited ones included; at most $MAX_TAGS"
}

cmd_spawn() {
  local usage="usage: trellis spawn <profile> [name] [--tag <key> <value>]..."
  [[ $# -ge 1 ]] || die "$usage"
  local profile=$1 name=$1
  shift
  if [[ $# -gt 0 && "$1" != --tag ]]; then name=$1; shift; fi
  spawn_tags "$@"
  valid_profile "$profile"; valid_name "$name"; reserved_name "$name"
  refuse_if_killed spawn
  load_site
  load_profile "$profile"
  github_grants_mapped "$profile"
  agent_lock "$name"
  local dir=$AGENTS_DIR/$name c k
  [[ ! -e "$dir/token" ]] || die "agent $name already exists"
  [[ ! -e "$dir/principal" ]] || die "$name is a principal (ADR 0040); trellis destroy $name removes it"
  # A directory without a token is a kept workspace or a failed spawn. Only the operator's spawn reuses it: an
  # agent's would read or wipe files it never owned, and record itself as their owner (ADR 0032).
  [[ -z "$AS" || ! ( -e "$dir" || -L "$dir" ) ]] \
    || refuse "$name is left from an earlier agent (a kept workspace or a failed spawn): destroy it first if you own it; only the operator's spawn reuses it"
  for k in zeroclaw pi; do
    c=$(agent_container "$name" "$k")
    ! docker container inspect "$c" >/dev/null 2>&1 || die "container $c already exists (trellis destroy $name)"
  done
  gateway_running || die "the gateway isn't running (trellis up gateway)"
  local net=() resolv
  agent_network
  agent_image
  [[ -z "${P[claude_model]}" ]] || claude_token >/dev/null

  SPAWNING=$name
  install -d -m 0750 "$dir"
  [[ ! -d "$dir/workspace" ]] || say "reusing the kept workspace in $dir/workspace"
  local s
  for s in workspace state; do [[ -d "$dir/$s" ]] || install -d -m 0750 "$dir/$s"; done
  rm -f "$dir/destroying"   # from a destroy of a failed spawn that stopped part-way
  printf '%s\n' "$profile" >"$dir/profile"
  printf '%s\n' "${P[kind]}" >"$dir/kind"
  printf '%s\n' "$OWNER" >"$dir/owner"   # ADR 0032; policy.sh
  local k; rm -f "$dir/tags"
  for k in "${!TAGS[@]}"; do printf '%s=%s\n' "$k" "${TAGS[$k]}"; done | LC_ALL=C sort >"$dir/tags"
  (umask 022; printf '%s\n' "$resolv" >"$dir/resolv.conf")
  (umask 077; od -An -N32 -tx1 /dev/urandom | tr -d ' \n' >"$dir/token.new")
  agent_chown "$dir"
  (umask 022; agent_render "$name" "$profile" "$dir/token.new" "")
  agent_check "$dir"

  gw_lock   # from the token change to the applied config (review F8)
  mv "$dir/token.new" "$dir/token"
  apply_gateway_config   # returns once the gateway's log confirms it loaded the new key
  agent_create "$name" "$profile" "$dir"
  refuse_if_killed "starting $name"   # kill-all ran during this spawn
  svc_enable "$(agent_unit "$name" "${P[kind]}")"
  SPAWNING=""
  agent_up_message "$name" "$profile" up
}

# recreate <agent>: rebuild the agent's container from its current profile and image (e.g. a rebuilt
# image; memory, pids or model; a new Claude token needs only `up gateway`, ADR 0034), keeping workspace/,
# state/ and its gateway token (ADR 0019). The config and resolv.conf are re-rendered and checked before
# the agent is stopped, so a bad profile leaves it running as it was. The gateway config is re-applied only
# if the rendered one differs from the installed one (a changed model, budget or Claude setting).
RECREATING="" RECREATE_STOPPED=0
recreate_cleanup() {
  [[ -n "$RECREATING" ]] || return 0
  local dir=$AGENTS_DIR/$RECREATING
  rm -f "$dir/config.toml.new" "$dir/models.json.new" "$dir/mcp.json.new" "$dir/resolv.conf.new"
  (( RECREATE_STOPPED )) || return 0
  echo "trellis: recreate of $RECREATING failed after stopping it: the agent is down, and its old" \
       "container may be gone. Workspace, state and gateway token are kept. Fix the cause above, then" \
       "rerun: trellis recreate $RECREATING" >&2
}

cmd_recreate() {
  [[ $# -eq 1 ]] || die "usage: trellis recreate <agent>"
  local name=$1
  valid_name "$name"; reserved_name "$name"
  refuse_if_killed recreate
  agent_lock "$name"
  local dir=$AGENTS_DIR/$name profile
  [[ -e "$dir/token" ]] || die "no such agent: $name (create it with trellis spawn)"
  local s
  for s in workspace state; do [[ -d "$dir/$s" ]] || die "$dir/$s is missing; destroy and spawn $name instead"; done
  [[ -r "$dir/profile" ]] || die "$dir/profile is missing; destroy and spawn $name instead"
  profile=$(<"$dir/profile")
  valid_profile "$profile"
  load_site
  load_profile "$profile"
  github_grants_mapped "$profile"
  # The kind fixes the container and unit names and the state layout: a changed kind isn't a recreate. An
  # agent spawned before kinds were recorded is checked by its containers, and gets its kind recorded.
  local other=pi; [[ "${P[kind]}" == pi ]] && other=zeroclaw
  if [[ "$(agent_kind "$name")" != "${P[kind]}" ]] \
     || docker container inspect "$(agent_container "$name" "$other")" >/dev/null 2>&1; then
    die "profile $profile is now kind ${P[kind]}, but $name was a $other agent: destroy and spawn it instead"
  fi
  printf '%s\n' "${P[kind]}" >"$dir/kind"
  local net=() resolv f
  agent_network
  agent_image
  [[ -z "${P[claude_model]}" ]] || claude_token >/dev/null

  # Render and check while the agent still runs; on failure only the .new files are removed.
  RECREATING=$name
  (umask 022; agent_render "$name" "$profile" "$dir/token" .new)
  (umask 022; printf '%s\n' "$resolv" >"$dir/resolv.conf.new")
  CFG_SUFFIX=.new agent_check "$dir"
  gw_lock   # the comparison and the apply see the same config (review F8)
  if ! cmp -s <(render_gateway_config) "$GW_DIR/config.yaml"; then
    apply_gateway_config
    say "gateway config re-applied: it differed from the installed one (this agent's model, budget or Claude"         "setting, or any other pending profile change, as trellis reload would apply)"
  fi
  gateway_running || say "warning: the gateway isn't running; $name can't reach models until: trellis up gateway"

  local unit
  unit=$(agent_unit "$name" "${P[kind]}")
  RECREATE_STOPPED=1
  svc_stop "$unit"
  for f in $(agent_config_files); do mv "$dir/$f.new" "$dir/$f"; done
  mv "$dir/resolv.conf.new" "$dir/resolv.conf"
  docker rm -f "$(agent_container "$name" "${P[kind]}")" >/dev/null 2>&1 || true
  agent_create "$name" "$profile" "$dir"
  refuse_if_killed "starting $name"   # kill-all ran during this recreate
  svc_enable "$unit"
  RECREATING=""
  agent_up_message "$name" "$profile" "recreated, image $(agent_image_tag)"
}

# attach <agent>: join a pi agent's tmux session. Needs a terminal. The tmux client in the container needs

DESTROYING=""
destroy_failed() {
  [[ -n "$DESTROYING" ]] || return 0
  local dir=$AGENTS_DIR/$DESTROYING
  [[ -e "$dir/token" ]] || mv -f "$dir/token.revoking" "$dir/token" 2>/dev/null || true
  echo "trellis: destroy of $DESTROYING stopped before its gateway key was confirmed revoked: the gateway may" \
       "still accept it. The agent is stopped and its files are kept, token included. Fix the cause above," \
       "then rerun: trellis destroy $DESTROYING (or trellis kill-all to shut the gateway now)" >&2
}

# destroy <name>: the agent and, depth-first, every agent it owns (ADR 0032), children before their owner.
# --keep-workspace keeps only the named agent's workspace.
cmd_destroy() {
  [[ $# -ge 1 && $# -le 2 ]] || die "usage: trellis destroy <name> [--keep-workspace]"
  local name=$1 keep=0 n
  case "${2:-}" in "") ;; --keep-workspace) keep=1 ;; *) die "unknown option: $2" ;; esac
  valid_name "$name"; reserved_name "$name"
  agent_lock "$name"
  [[ -d "$AGENTS_DIR/$name" ]] || docker container inspect "$(agent_container "$name" "$(agent_kind "$name")")" \
    >/dev/null 2>&1 || die "no such agent: $name"
  doom "$name"
  (( ${#DOOMED[@]} == 1 )) || say "destroying $name and what it owns, children first: ${DOOMED[*]}"
  for n in "${DOOMED[@]}"; do
    if [[ "$n" == "$name" ]]; then destroy_one "$n" "$keep"; else destroy_one "$n" 0; fi
  done
}

# doom NAME: NAME's lock is held. Mark NAME as being destroyed (from now on its --as calls are refused, and
# those of what it owns), take the lock of each agent it owns and doom that one, then add NAME to DOOMED,
# after its children. Every lock is taken before anything is removed, and before gw_lock; an agent's
# --as spawn holds its lock, so it can't gain a child meanwhile. A lock that's held stops the destroy with
# nothing removed; the marks stay, and rerunning it continues.
DOOMED=()
doom() {
  local c
  local -a kids
  [[ ! -d "$AGENTS_DIR/$1" ]] || : >"$AGENTS_DIR/$1/destroying"
  mapfile -t kids < <(children "$1")
  for c in "${kids[@]}"; do agent_lock "$c"; doom "$c"; done
  DOOMED+=("$1")
}

# destroy_one NAME KEEP: stop and remove one agent; its lock is held. KEEP=1 keeps its workspace.
destroy_one() {
  local name=$1 keep=$2 dir=$AGENTS_DIR/$1 kind c unit
  kind=$(agent_kind "$name")
  c=$(agent_container "$name" "$kind"); unit=$(agent_unit "$name" "$kind")
  svc_stop "$unit"
  docker rm -f "$c" >/dev/null 2>&1 || true
  # A destroy killed half-way through the revocation left the token aside: put it back first.
  [[ ! -e "$dir/token.revoking" || -e "$dir/token" ]] || mv "$dir/token.revoking" "$dir/token"
  if [[ -e "$dir/token" ]]; then
    # Revoke the key before anything else goes (review F7): the token is set aside (so the render leaves
    # its key out), the config applied, and the token deleted only once the gateway confirmed the reload.
    # If that fails, destroy_failed puts the token back, so a rerun revokes it again.
    gw_lock   # review F8
    mv -f "$dir/token" "$dir/token.revoking"
    DESTROYING=$name
    apply_gateway_config
    DESTROYING=""
    rm -f "$dir/token.revoking"
    say "gateway key for $name revoked"
  fi
  [[ -d "$dir" ]] || { say "agent $name destroyed"; return; }
  rm -f "$dir/token.new" "$dir/config.toml" "$dir/models.json" "$dir/mcp.json" "$dir/profile" "$dir/kind" \
        "$dir/resolv.conf" "$dir/owner" "$dir/destroying" "$dir/principal" "$dir/tags"
  local subs=(state) wipe=() s
  (( keep )) || subs+=(workspace)
  for s in "${subs[@]}"; do
    [[ -d "$dir/$s" ]] || continue
    # Still trellis's if a spawn failed before handing it to uid 10001: remove it directly.
    if [[ -O "$dir/$s" ]]; then rm -rf -- "${dir:?}/$s"; else wipe+=("$s"); fi
  done
  if (( ${#wipe[@]} )); then
    if [[ "$kind" == pi ]]; then ensure_pi_image; HELPER_IMAGE=$PI_IMAGE; else ensure_zc_image; HELPER_IMAGE=$ZC_IMAGE; fi
    agent_wipe "$dir" "${wipe[@]}"
    for s in "${wipe[@]}"; do rmdir "$dir/$s"; done
  fi
  if (( keep )) && [[ -d "$dir/workspace" ]]; then
    say "agent $name destroyed; workspace kept in $dir/workspace (spawn $name again to reuse it)"
  else
    rmdir "$dir"
    say "agent $name destroyed"
  fi
}
