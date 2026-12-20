# shellcheck shell=bash
# trellis library, sourced by bin/trellis (never run directly). Agent helpers shared by the agent commands: kinds, images, mounts, docker flags, profiles.

# ---------------------------------------------------------------- agents
# Two kinds of agent, set by the profile's `kind` (ADR 0012): zeroclaw (container zc-<name>, unit
# trellis-agent@<name>) and pi (container pi-<name>, unit trellis-pi@<name>).
# $AGENTS_DIR/<name>/
#   profile       the profile name                          trellis
#   kind          zeroclaw or pi, recorded at spawn         trellis; the profile's kind may change later
#   token         the agent's gateway token, 0600           trellis; present = registered at the gateway
#   config.toml   zeroclaw: rendered config, 0644           mounted read-only over state/config.toml
#   models.json   pi: rendered models.json, 0644            mounted read-only over state/models.json
#   mcp.json      pi: rendered mcp.json, 0644               mounted read-only over state/mcp.json (ADR 0032:
#                 the broker's tools for an agent with a broker grant; no servers otherwise)
#   workspace/    /workspace                                uid 10001
#   state/        zeroclaw: /home/zc/.zeroclaw (ZEROCLAW_CONFIG_DIR)                 uid 10001
#                 pi: /home/pi/.pi/agent (PI_CODING_AGENT_DIR: sessions, auth.json)
# The config is read-only to the agent: ZeroClaw rewrites its own config.toml (it does on /bind pairing),
# and a writable config would let a prompt-injected agent loosen its own approval rules. ZeroClaw doesn't
# write the config at startup (checked natively, v0.9.0, 2026-12-13); its own state goes to data/,
# state/, shared/ and .secret_key in the same directory.

# agent_kind NAME: zeroclaw or pi, as recorded at spawn, so an edited or deleted profile can't make destroy
# stop the wrong unit. For an agent spawned before kinds were recorded, from its profile, else from the
# containers that exist (an agent directory whose profile file is gone, e.g. a spawn that failed early).
agent_kind() {
  local kind="" prof=""
  [[ -r "$AGENTS_DIR/$1/kind" ]] && kind=$(<"$AGENTS_DIR/$1/kind")
  case "$kind" in zeroclaw|pi) echo "$kind"; return ;; esac
  [[ -r "$AGENTS_DIR/$1/profile" ]] && prof=$(<"$AGENTS_DIR/$1/profile")
  if [[ "$prof" =~ $NAME_RE && -f "$TR_OPT/profiles/$prof.yaml" ]]; then
    load_profile "$prof"; echo "${P[kind]}"
  elif docker container inspect "pi-$1" >/dev/null 2>&1; then echo pi
  else echo zeroclaw
  fi
}
agent_container() { case "$2" in pi) echo "pi-$1" ;; *) echo "zc-$1" ;; esac; }
agent_unit()      { case "$2" in pi) echo "pi@$1" ;; *) echo "agent@$1" ;; esac; }

ensure_pi_image() { pi_image_tag; ensure_image "$PI_IMAGE" pi "${PI_BUILD_ARGS[@]}"; }

ensure_zc_image() { zc_image_tag; ensure_image "$ZC_IMAGE" zeroclaw "${ZC_BUILD_ARGS[@]}"; }

# trellis can't own files for uid 10001, so one-shot containers (no network, gVisor, read-only rootfs)
# do it. They mount workspace/ and state/ on their own, never the agent directory: that is trellis's,
# mode 0750, so neither capability-less root nor uid 10001 could traverse it (and it holds the token).
# agent_mounts DIR SUBDIR...: -v flags putting each subdirectory at /a/<subdir>.
agent_mounts() {
  local dir=$1 s; shift
  for s in "$@"; do printf '%s\n' -v "$dir/$s:/a/$s"; done
}

agent_chown() {
  local mounts
  mapfile -t mounts < <(agent_mounts "$1" workspace state)
  docker run --rm "${BASE_FLAGS[@]}" "${HELPER_LIMITS[@]}" --network none --user 0 --cap-add CHOWN "${mounts[@]}" \
    --entrypoint chown "$HELPER_IMAGE" "$ZC_UID:$ZC_UID" /a/workspace /a/state
}

# agent_wipe DIR SUBDIR...: empty the subdirectories, as the agent's own uid (no capabilities needed).
agent_wipe() {
  local dir=$1 s mounts paths=(); shift
  mapfile -t mounts < <(agent_mounts "$dir" "$@")
  for s in "$@"; do paths+=("/a/$s"); done
  docker run --rm "${BASE_FLAGS[@]}" "${HELPER_LIMITS[@]}" --network none --user "$ZC_UID:$ZC_UID" "${mounts[@]}" \
    --entrypoint /bin/sh "$HELPER_IMAGE" -c 'chmod -R u+rwX "$@" 2>/dev/null; find "$@" -mindepth 1 -delete' sh "${paths[@]}"
}

# The rendered config is mounted from DIR/<file>$CFG_SUFFIX: empty, except while recreate checks a new one.
CFG_SUFFIX=""

# agent_docker VERB DIR ARGS...: docker with an agent's hardening and mounts (memory and pids from P, the
# loaded profile).
agent_docker() {
  local verb=$1 dir=$2; shift 2
  docker "$verb" "${BASE_FLAGS[@]}" --user "$ZC_UID:$ZC_UID" \
    --memory "${P[memory]}" --memory-swap "${P[memory]}" --pids-limit "${P[pids]}" \
    --tmpfs /home/zc:rw,mode=1777,size=64m \
    -e ZEROCLAW_CONFIG_DIR=/home/zc/.zeroclaw \
    -v "$dir/workspace:/workspace" \
    -v "$dir/state:/home/zc/.zeroclaw" \
    -v "$dir/config.toml$CFG_SUFFIX:/home/zc/.zeroclaw/config.toml:ro" \
    "$@"
}

# pi_docker VERB DIR ARGS...: docker with a pi agent's hardening and mounts (limits, models and skills from P,
# the loaded profile). HOME is a tmpfs; pi's own directory is the state volume.
pi_docker() {
  local verb=$1 dir=$2; shift 2
  local claude=() github=() tf=$dir/token
  [[ -f "$tf" ]] || tf=$dir/token.new
  if [[ -n "${P[git]}" ]]; then
    # ADR 0032 step 4: GitHub through the gateway, the agent's token as the stand-in (github.sh).
    local -x GH_ENTERPRISE_TOKEN GIT_CONFIG_VALUE_2
    github_agent_env "$tf"
    github=("${GITHUB_AGENT_FLAGS[@]}")
  fi
  if [[ -n "${P[claude_model]}" ]]; then
    # ADR 0017, 0034: Claude Code (run by pi-claude-bridge) through the gateway's claude-* route, which adds
    # the operator's token; the container has only the image's placeholder CLAUDE_CODE_OAUTH_TOKEN. The
    # agent's gateway token rides in x-trellis-token, and reaches docker by name from this process's
    # environment, never as an argument (visible in ps).
    local -x ANTHROPIC_CUSTOM_HEADERS
    ANTHROPIC_CUSTOM_HEADERS="x-trellis-token: $(<"$tf")"
    claude=(-e ANTHROPIC_CUSTOM_HEADERS
            -e "TRELLIS_CLAUDE_MODEL=${P[claude_model]}"
            -e ANTHROPIC_BASE_URL=http://gateway:4000
            -e CLAUDE_CONFIG_DIR=/home/pi/.pi/agent/claude
            -e DISABLE_AUTOUPDATER=1 -e CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC=1)
  fi
  docker "$verb" "${BASE_FLAGS[@]}" --user "$ZC_UID:$ZC_UID" \
    --memory "${P[memory]}" --memory-swap "${P[memory]}" --pids-limit "${P[pids]}" \
    --tmpfs /home/pi:rw,mode=1777,size=256m \
    -e "TRELLIS_MODEL=${P[model]}" -e "TRELLIS_SKILLS=${P[skills]}" -e "TRELLIS_SUBAGENTS=${P[subagents]}" \
    "${claude[@]}" "${github[@]}" \
    -v "$dir/workspace:/workspace" \
    -v "$dir/state:/home/pi/.pi/agent" \
    -v "$dir/models.json$CFG_SUFFIX:/home/pi/.pi/agent/models.json:ro" \
    -v "$dir/mcp.json$CFG_SUFFIX:/home/pi/.pi/agent/mcp.json:ro" \
    "$@"
}

# claude_token: print the operator's Claude Code token (ADR 0017), checked for shape. Minted once with
# `claude setup-token` (Anthropic's sign-in flow). Only the gateway gets it (ADR 0034): spawn and recreate
# call this to refuse a Claude profile while the token is missing, rather than leave the agent to a 403.
claude_token() {
  local t
  [[ -r "$CLAUDE_TOKEN_FILE" ]] || die "no Claude token: $CLAUDE_TOKEN_FILE (see site.example/secrets.README)"
  t=$(<"$CLAUDE_TOKEN_FILE")
  [[ "$t" =~ ^sk-ant-oat01-[A-Za-z0-9_-]{20,300}$ ]] || die "$CLAUDE_TOKEN_FILE doesn't look like a setup-token token"
  printf '%s' "$t"
}

# P: the loaded profile, filled by load_profile from `render.py profile`'s P_<FIELD>=value lines
# (P_CLAUDE_MODEL becomes P[claude_model]). render.py holds the only list of fields: one it stops printing
# fails under set -u instead of reading as empty. claude_model is empty unless the profile enables Claude
# Code (ADR 0017); skills is space-separated (ADR 0033); git is space-separated repo=level, empty without a
# git grant (ADR 0032).
declare -A P=()
# load_profile NAME: fill P from profiles/NAME.yaml, checked by render.py.
load_profile() {
  local out k v file=""
  P=()
  if (( BASHPID == $$ )); then
    # Keep the render server in this shell: a command substitution would close its file descriptors.
    tmp_dir
    file=$TMP_DIR/profile
    render profile "$TR_OPT/profiles/$1.yaml" >"$file" || exit 1
    while IFS='=' read -r k v; do
      [[ "$k" =~ ^P_([A-Z_]+)$ ]] || die "render.py profile printed an unexpected line: $k"
      P[${BASH_REMATCH[1],,}]=$v
    done <"$file"
  else
    out=$(render profile "$TR_OPT/profiles/$1.yaml") || exit 1
    while IFS='=' read -r k v; do
      [[ "$k" =~ ^P_([A-Z_]+)$ ]] || die "render.py profile printed an unexpected line: $k"
      P[${BASH_REMATCH[1],,}]=$v
    done <<<"$out"
  fi
  return 0
}

# operator: the owner record of the operator's agents (policy.sh), so no agent may have that name.
reserved_name() { case "$1" in gateway|resolver|operator) die "reserved name: $1" ;; esac; }

# The helpers below are shared by spawn and recreate. They read the loaded profile (P, from load_profile)
# and, for agent_create, the caller's `net`.

# agent_network: check the agent's network prerequisites, and set `net` (docker flags) and `resolv` (its
# resolv.conf), declared local by the caller. Needs load_site.
# Docker's embedded DNS (127.0.0.11) doesn't work under runsc: inside the sandbox that address is gVisor's
# own loopback, so every lookup fails (seen on the first spawn, 2026-12-13). Agents therefore get the
# gateway in /etc/hosts and their own resolv.conf: web -> the resolver directly (so its log sees the
# agent's IP; review H5), sealed -> nothing (fails at once). No search domain, so the host's (e.g. a
# tailnet name) doesn't leak in.
agent_network() {
  case "${P[network]}" in
    web)
      [[ "$(docker inspect -f '{{.State.Running}}' tr-dns 2>/dev/null)" == true ]] \
        || die "the resolver isn't running (trellis up resolver)"
      net=(--network tr-web --add-host "gateway:$TR_WEB_GATEWAY_IP")
      resolv="nameserver $TR_WEB_RESOLVER_IP"$'\n'"options ndots:0 timeout:2 attempts:2" ;;
    sealed)
      net=(--network tr-sealed --add-host "gateway:$TR_SEALED_GATEWAY_IP")
      resolv="nameserver 127.0.0.1"$'\n'"options timeout:1 attempts:1" ;;
    *) die "unknown network mode: ${P[network]}" ;;
  esac
}

# agent_image: build the image for the profile's kind if needed; pi agents also use it as the helper image.
agent_image() {
  case "${P[kind]}" in
    pi) ensure_pi_image; HELPER_IMAGE=$PI_IMAGE ;;
    *)  ensure_zc_image; HELPER_IMAGE=$ZC_IMAGE ;;
  esac
}
agent_image_tag() { case "${P[kind]}" in pi) echo "$PI_IMAGE" ;; *) echo "$ZC_IMAGE" ;; esac; }

# agent_config_files: the rendered config's file names in the agent directory, for the profile's kind.
agent_config_files() { case "${P[kind]}" in pi) echo models.json mcp.json ;; *) echo config.toml ;; esac; }

# agent_render NAME PROFILE TOKEN-FILE SUFFIX: write the agent's rendered config into its directory, each
# file named with SUFFIX (recreate renders .new files and checks them before it moves them in).
agent_render() {
  local name=$1 profile=$2 tf=$3 sfx=$4 dir=$AGENTS_DIR/$1 prof=$TR_OPT/profiles/$2.yaml
  if [[ "${P[kind]}" == pi ]]; then
    render pi-models "$prof" "$tf" >"$dir/models.json$sfx"
    render pi-mcp "$prof" "$tf" >"$dir/mcp.json$sfx"
  else
    render agent-config "$TR_OPT/profiles/templates/${P[network]}.config.toml" \
      "$prof" "$name" "$tf" "$TELEGRAM_USER_ID" >"$dir/config.toml$sfx"
  fi
}

# agent_check DIR: check the rendered config, offline, in the agent's real mount layout (CFG_SUFFIX
# selects a not-yet-installed config: recreate checks config.toml.new / models.json.new).
agent_check() {
  local dir=$1 warn
  if [[ "${P[kind]}" == pi ]]; then
    # pi, like ZeroClaw, only warns about a bad models.json and exits 0 (v1.10.0), so check that it lists
    # the profile's model without warnings (offline: PI_OFFLINE=1).
    warn=$(pi_docker run "$dir" --rm --network none --entrypoint trellis-pi "$PI_IMAGE" \
             --list-models "${P[model]}" </dev/null 2>&1) \
      || { printf '%s\n' "$warn" >&2; die "pi config check failed"; }
    if grep -qi 'warning' <<<"$warn" || ! grep -qE "^opencode-go +${P[model]}( |\$)" <<<"$warn"; then
      printf '%s\n' "$warn" >&2; die "pi didn't accept the rendered models.json, or doesn't know ${P[model]} (see above)"
    fi
    if [[ -n "${P[claude_model]}" ]]; then
      warn=$(pi_docker run "$dir" --rm --network none --entrypoint trellis-pi "$PI_IMAGE" \
               --list-models "${P[claude_model]}" </dev/null 2>&1) \
        || { printf '%s\n' "$warn" >&2; die "pi config check (Claude) failed"; }
      if grep -qi 'warning' <<<"$warn" || ! grep -qE "^claude-bridge +${P[claude_model]}( |\$)" <<<"$warn"; then
        printf '%s\n' "$warn" >&2; die "pi-claude-bridge doesn't offer ${P[claude_model]} (see above)"
      fi
    fi
  else
    # ZeroClaw resets a malformed config section to its defaults with only a warning, and exits 0
    # (v0.9.0), so check its warnings.
    warn=$(agent_docker run "$dir" --rm --network none --entrypoint zeroclaw "$ZC_IMAGE" config list 2>&1 >/dev/null) \
      || { printf '%s\n' "$warn" >&2; die "zeroclaw config check failed"; }
    if grep -qiE 'malformed|reset to defaults|migrat' <<<"$warn"; then
      printf '%s\n' "$warn" >&2; die "zeroclaw didn't accept the rendered config as written (see above)"
    fi
  fi
}

# agent_create NAME PROFILE DIR: create (not start) the agent's container from the current profile, image,
# secrets and the caller's `net`. Hardening comes from pi_docker/agent_docker (BASE_FLAGS, limits).
agent_create() {
  local name=$1 profile=$2 dir=$3
  local create=(--name "$(agent_container "$name" "${P[kind]}")" --label trellis.role=agent
                --label "trellis.profile=$profile" "${net[@]}" -v "$dir/resolv.conf:/etc/resolv.conf:ro")
  if [[ "${P[kind]}" == pi ]]; then
    pi_docker create "$dir" "${create[@]}" "$PI_IMAGE" >/dev/null
  else
    agent_docker create "$dir" "${create[@]}" "$ZC_IMAGE" >/dev/null
  fi
}

agent_up_message() {
  local name=$1 profile=$2 what=$3
  if [[ "${P[kind]}" == pi ]]; then
    say "agent $name $what (pi, profile $profile, model ${P[claude_model]:-${P[model]}}). Attach: trellis attach $name; one-shot: trellis run $name < task.md"
  else
    say "agent $name $what (profile $profile, model ${P[model]}). Logs: trellis logs $name"
  fi
}
