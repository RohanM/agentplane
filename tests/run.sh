#!/usr/bin/env bash
# The agentplane test suite (ADR 0022). Run from anywhere; needs no docker, sudo or network.
#   tests/run.sh [--all] [--offline] [--strict] [-v] [-j N] [PATTERN...]
#     --all       also run the tracker tests (real bd, ~55 s) when nothing they cover changed since main
#     --strict    a skipped test fails the run (CI, .github/workflows/checks.yml: a failed download fails)
#     --offline   don't download the pinned agentgateway, gh, bd, Node and pi (their tests are skipped unless cached)
#     -v          more output from the unit tests
#     -j N        run N tests at a time (default: AP_TEST_JOBS, else the number of CPUs, at most 8)
#     PATTERN     run only the tests whose id contains it (e.g. agentctl.Spawn); shellcheck always runs
# Steps: shellcheck on every shell script (in the background, reported last); the unittest suites in tests/test_*.py (render.py, agentctl under
# stubs, claude-token, and the gateway config under the pinned agentgateway --validate-only) and
# orchestration/tests/test_*.py (orchestrate and the tracker scripts, ADR 0028).
# Exits non-zero if anything failed.
set -euo pipefail

REPO=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
cd "$REPO"
# shellcheck source=SCRIPTDIR/../versions.env
source "$REPO/versions.env"

OFFLINE=0 ALL=0 PATTERNS=0
args=()
while (( $# )); do
  case "$1" in
    --offline) OFFLINE=1 ;;
    --all) ALL=1 ;;
    -h|--help) sed -n '2,12p' "$0"; exit 0 ;;
    -j) args+=("$1" "${2:-}"); shift ;;
    -*) args+=("$1") ;;
    *) PATTERNS=1; args+=("$1") ;;
  esac
  shift
done
CACHE=$REPO/tmp/test-cache   # gitignored (/tmp/), never installed (install.sh excludes /tmp)
failed=()
bold() { printf '\033[1m%s\033[0m\n' "$*"; }
note() { printf '  %s\n' "$*"; }

need() { command -v "$1" >/dev/null || { echo "tests/run.sh: $1 is missing (Debian: apt install $2)" >&2; exit 1; }; }
need shellcheck shellcheck
need python3 python3
python3 -c 'import yaml' 2>/dev/null || { echo "tests/run.sh: PyYAML is missing (Debian: apt install python3-yaml)" >&2; exit 1; }

# ---------------------------------------------------------------- temporary files
# Several tests run stub scripts they copy into TMPDIR. Where that's mounted noexec (/tmp in an agent's
# container: Docker's --tmpfs default), use tmp/scratch in the repo (gitignored) instead, and keep the old
# TMPDIR (a tmpfs there: much faster) for the directories nothing is run from (AP_TEST_DATA_TMPDIR,
# tests/support.py).
can_exec_in() {
  local probe ok=1
  probe=$(mktemp "$1/ap-exec.XXXXXX" 2>/dev/null) || return 1
  printf '#!/bin/sh\n' >"$probe"
  chmod 0700 "$probe" && "$probe" 2>/dev/null && ok=0
  rm -f "$probe"
  return "$ok"
}
if ! can_exec_in "${TMPDIR:-/tmp}"; then
  note "can't run scripts from ${TMPDIR:-/tmp} (noexec?): using tmp/scratch for the files that are run"
  export AP_TEST_DATA_TMPDIR=${TMPDIR:-/tmp}
  export TMPDIR=$REPO/tmp/scratch
  mkdir -p "$TMPDIR"
fi

# ---------------------------------------------------------------- shellcheck
# Every shell script in the tree, found afresh each run: *.sh, and files whose first line is a sh/bash
# shebang. Tracked and untracked files alike (not ignored ones), so a new script is checked before commit.
list_files() {
  if git -C "$REPO" rev-parse --is-inside-work-tree >/dev/null 2>&1; then
    git -C "$REPO" ls-files -z --cached --others --exclude-standard
  else
    find . -path ./.git -prune -o -path ./tmp -prune -o -type f -printf '%P\0'
  fi
}
SHEBANG_RE='^#!.*[/ ](ba|da)?sh( |$)'
scripts=() libs=()
while IFS= read -r -d '' f; do
  [[ -f "$f" ]] || continue
  first=""
  [[ "$f" == *.sh ]] || { IFS= read -r -n 256 first <"$f" || true; } 2>/dev/null   # a builtin: no process per file
  if [[ "$f" == *.sh || "$first" =~ $SHEBANG_RE ]]; then
    if [[ "$f" == lib/agentctl/* ]]; then libs+=("$f"); else scripts+=("$f"); fi
  fi
done < <(list_files | sort -z)

# The two shellcheck runs go in the background, alongside the unit tests (it needs several seconds of one CPU), and
# reports at the end. Its exit status goes to a file of its own, next to its output.
SC_DIR=$(mktemp -d "${TMPDIR:-/tmp}/ap-shellcheck.XXXXXX")
sc_pid=""
cleanup() {
  [[ -z "$sc_pid" ]] || kill "$sc_pid" 2>/dev/null || true
  rm -rf "$SC_DIR"
}
trap cleanup EXIT
(
  # agentctl's library files set variables that other files use (SC2034 can't see across them); shellcheck -x
  # on bin/agentctl doesn't report problems inside sourced files, so each is checked on its own too.
  shellcheck -x "${scripts[@]}" >"$SC_DIR/scripts.out" 2>&1; echo $? >"$SC_DIR/scripts.rc"
  shellcheck -x -e SC2034 "${libs[@]}" >"$SC_DIR/libs.out" 2>&1; echo $? >"$SC_DIR/libs.rc"
) &
sc_pid=$!
report_shellcheck() {
  wait "$sc_pid" || true
  sc_pid=""
  bold "shellcheck (${#scripts[@]} scripts, ${#libs[@]} agentctl library files)"
  cat "$SC_DIR/scripts.out"
  if [[ "$(cat "$SC_DIR/scripts.rc" 2>/dev/null)" == 0 ]]; then note "ok"; else failed+=(shellcheck); fi
  cat "$SC_DIR/libs.out"
  if [[ "$(cat "$SC_DIR/libs.rc" 2>/dev/null)" == 0 ]]; then note "ok (library files, SC2034 off)"; else failed+=(shellcheck-lib); fi
}
bold "agentctl library files sourced"
for f in "${libs[@]}"; do
  grep -qF "source \"\$AP_OPT/$f\"" bin/agentctl || { echo "  $f isn't sourced by bin/agentctl"; failed+=(lib-sourced); }
done
(( ${#failed[@]} )) || note "ok (${#libs[@]} files)"

# ---------------------------------------------------------------- the pinned agentgateway binary
# For test_gateway_validate.py: $AGENTGATEWAY_BIN, else agentgateway on PATH, else the cache, else a
# download from the release (versions.env). Each candidate must match AGENTGATEWAY_SHA256.
sha_ok() { [[ -f "$1" ]] && echo "$AGENTGATEWAY_SHA256  $1" | sha256sum -c --status - 2>/dev/null; }
find_agw() {
  local c cached=$CACHE/agentgateway-$AGENTGATEWAY_VERSION
  if [[ -n "${AGENTGATEWAY_BIN:-}" ]]; then
    sha_ok "$AGENTGATEWAY_BIN" || { note "AGENTGATEWAY_BIN=$AGENTGATEWAY_BIN doesn't match versions.env's sha256" >&2; return 1; }
    echo "$AGENTGATEWAY_BIN"; return
  fi
  c=$(command -v agentgateway || true)
  if [[ -n "$c" ]] && sha_ok "$c"; then echo "$c"; return; fi
  if sha_ok "$cached"; then echo "$cached"; return; fi
  (( OFFLINE )) && return 1
  command -v curl >/dev/null || { note "curl is missing; can't download agentgateway" >&2; return 1; }
  note "downloading agentgateway $AGENTGATEWAY_VERSION (~100 MB, once; cached in tmp/test-cache/)" >&2
  mkdir -p "$CACHE"
  rm -f "$cached.part"
  curl -fsSL --connect-timeout 10 --max-time 600 -o "$cached.part" \
    "https://github.com/agentgateway/agentgateway/releases/download/$AGENTGATEWAY_VERSION/$AGENTGATEWAY_ASSET" \
    || { rm -f "$cached.part"; note "download failed (offline?)" >&2; return 1; }
  sha_ok "$cached.part" || { rm -f "$cached.part"; note "downloaded file doesn't match versions.env's sha256" >&2; return 1; }
  chmod 0755 "$cached.part" && mv "$cached.part" "$cached"
  echo "$cached"
}
bold "agentgateway $AGENTGATEWAY_VERSION"
if agw=$(find_agw); then
  export AGENTGATEWAY_BIN=$agw
  note "using $agw (sha256 ok)"
else
  [[ -z "${AGENTGATEWAY_BIN:-}" ]] || failed+=(agentgateway-bin)
  unset AGENTGATEWAY_BIN
  note "SKIPPING the gateway config validation: no verified binary$( (( OFFLINE )) && echo ' (--offline)')"
fi

# ---------------------------------------------------------------- the pinned gh binary
# For test_gateway_validate.py (the orchestrate skill's land, through the gateway, with the pi image's gh): $GH_TEST_BIN,
# else the cache, else a download of the release asset (versions.env GH_*), both checksums checked.
gh_ok() { [[ -f "$1" ]] && echo "$GH_BIN_SHA256  $1" | sha256sum -c --status - 2>/dev/null; }
find_gh() {
  local cached=$CACHE/gh-${GH_VERSION#v} work
  if [[ -n "${GH_TEST_BIN:-}" ]]; then
    gh_ok "$GH_TEST_BIN" || { note "GH_TEST_BIN=$GH_TEST_BIN doesn't match versions.env's GH_BIN_SHA256" >&2; return 1; }
    echo "$GH_TEST_BIN"; return
  fi
  if gh_ok "$cached"; then echo "$cached"; return; fi
  (( OFFLINE )) && return 1
  command -v curl >/dev/null || { note "curl is missing; can't download gh" >&2; return 1; }
  note "downloading gh $GH_VERSION (~15 MB, once; cached in tmp/test-cache/)" >&2
  mkdir -p "$CACHE"
  work=$(mktemp -d "$CACHE/gh.XXXXXX")
  if curl -fsSL --proto '=https' --connect-timeout 10 --max-time 600 -o "$work/$GH_ASSET" \
       "https://github.com/cli/cli/releases/download/$GH_VERSION/$GH_ASSET" \
     && echo "$GH_SHA256  $work/$GH_ASSET" | sha256sum -c --status - \
     && tar -xzf "$work/$GH_ASSET" -C "$work" --strip-components=2 "${GH_ASSET%.tar.gz}/bin/gh" && gh_ok "$work/gh"; then
    chmod 0755 "$work/gh" && mv "$work/gh" "$cached"
    rm -rf "$work"
    echo "$cached"
  else
    rm -rf "$work"; note "gh download or checksum failed (offline?)" >&2; return 1
  fi
}
bold "gh $GH_VERSION"
if gh=$(find_gh); then
  export GH_TEST_BIN=$gh
  note "using $gh (sha256 ok)"
else
  [[ -z "${GH_TEST_BIN:-}" ]] || failed+=(gh-bin)
  unset GH_TEST_BIN
  note "SKIPPING the orchestrate skill's land through the gateway: no verified gh$( (( OFFLINE )) && echo ' (--offline)')"
fi

# ---------------------------------------------------------------- the pinned pi
# For test_pi_subagents.py (the pi image's agentplane-pi, subagent extension and pstack, on the real pi): Node
# (versions.env NODE_*: the cache, else a download of nodejs.org's tarball, checksum checked), then pi and its
# dependencies from images/pi/package-lock.json with that Node's npm ci, which checks each package's sha512.
# Cached per lockfile. Without them those tests skip.
find_pi() {
  local node=$CACHE/node-${NODE_VERSION#v} lock mods work
  lock=$(sha256sum images/pi/package-lock.json | cut -c1-16)
  mods=$CACHE/pi-modules-$lock
  if [[ "$(cat "$node/.sha256" 2>/dev/null)" != "$NODE_SHA256" ]]; then
    (( OFFLINE )) && return 1
    if ! command -v curl >/dev/null || ! command -v xz >/dev/null; then
      note "curl or xz is missing; can't download Node" >&2; return 1
    fi
    note "downloading Node $NODE_VERSION (~30 MB, once; cached in tmp/test-cache/)" >&2
    mkdir -p "$CACHE"
    work=$(mktemp -d "$CACHE/node.XXXXXX")
    if curl -fsSL --proto '=https' --connect-timeout 10 --max-time 600 -o "$work/$NODE_ASSET" \
         "https://nodejs.org/dist/$NODE_VERSION/$NODE_ASSET" \
       && echo "$NODE_SHA256  $work/$NODE_ASSET" | sha256sum -c --status - \
       && mkdir "$work/node" && tar -xJf "$work/$NODE_ASSET" -C "$work/node" --strip-components=1; then
      rm -rf "$node" && echo "$NODE_SHA256" >"$work/node/.sha256" && mv "$work/node" "$node"
      rm -rf "$work"
    else
      rm -rf "$work"; note "Node download or checksum failed (offline?)" >&2; return 1
    fi
  fi
  if [[ ! -x "$mods/node_modules/.bin/pi" ]]; then
    (( OFFLINE )) && return 1
    note "installing pi from images/pi/package-lock.json (~200 MB, once per lockfile; cached in tmp/test-cache/)" >&2
    work=$(mktemp -d "$CACHE/pi.XXXXXX")
    cp images/pi/package.json images/pi/package-lock.json "$work/"
    if (cd "$work" && PATH="$node/bin:$PATH" npm ci --ignore-scripts --omit=dev --omit=optional --no-audit --no-fund \
          --loglevel=error >&2) && [[ "$(PATH="$node/bin:$PATH" "$work/node_modules/.bin/pi" --version)" == "$PI_VERSION" ]]; then
      rm -rf "$mods" && mv "$work" "$mods"
    else
      rm -rf "$work"; note "npm ci of images/pi failed (offline?)" >&2; return 1
    fi
  fi
  echo "$node/bin:$mods/node_modules"
}
bold "pi $PI_VERSION (Node $NODE_VERSION)"
if pi=$(find_pi); then
  export PI_TEST_NODE_BIN=${pi%%:*} PI_TEST_MODULES=${pi#*:}
  note "using $PI_TEST_MODULES"
else
  unset PI_TEST_NODE_BIN PI_TEST_MODULES
  note "SKIPPING the tests on the real pi: no verified Node or pi$( (( OFFLINE )) && echo ' (--offline)')"
fi

# ---------------------------------------------------------------- the pinned bd binary
# For orchestration/tests/test_orchestrate.py (a real tracker in a scratch directory): $BD_TEST_BIN, else the cache, else a
# download of the release asset (versions.env BD_*), both checksums checked. Without it those tests skip.
bd_ok() { [[ -f "$1" ]] && echo "$BD_BIN_SHA256  $1" | sha256sum -c --status - 2>/dev/null; }
find_bd() {
  local cached=$CACHE/bd-${BD_VERSION#v} work
  if [[ -n "${BD_TEST_BIN:-}" ]]; then
    bd_ok "$BD_TEST_BIN" || { note "BD_TEST_BIN=$BD_TEST_BIN doesn't match versions.env's BD_BIN_SHA256" >&2; return 1; }
    echo "$BD_TEST_BIN"; return
  fi
  if bd_ok "$cached"; then echo "$cached"; return; fi
  (( OFFLINE )) && return 1
  command -v curl >/dev/null || { note "curl is missing; can't download bd" >&2; return 1; }
  note "downloading bd $BD_VERSION (~55 MB, once; cached in tmp/test-cache/)" >&2
  mkdir -p "$CACHE"
  work=$(mktemp -d "$CACHE/bd.XXXXXX")
  if curl -fsSL --proto '=https' --connect-timeout 10 --max-time 600 -o "$work/$BD_ASSET" \
       "https://github.com/gastownhall/beads/releases/download/$BD_VERSION/$BD_ASSET" \
     && echo "$BD_SHA256  $work/$BD_ASSET" | sha256sum -c --status - \
     && tar -xzf "$work/$BD_ASSET" -C "$work" bd && bd_ok "$work/bd"; then
    chmod 0755 "$work/bd" && mv "$work/bd" "$cached"
    rm -rf "$work"
    echo "$cached"
  else
    rm -rf "$work"; note "bd download or checksum failed (offline?)" >&2; return 1
  fi
}
# The tracker tests take ~55 s of the suite's ~75 s, almost all of it bd (its embedded Dolt store costs
# ~0.5 s a call), and orchestration/ is frozen until ADR 0032 retires it. So they run only when asked
# (--all, a PATTERN, BD_TEST_BIN set) or when something they cover differs from main, committed or not.
# Without a main to compare with (an agent's clone, say), they run.
TRACKER_RE='^(orchestration/|tests/(support[.]py|runner[.]py|stubs/)|versions[.]env$)'
tracker_tests_wanted() {
  (( ALL || PATTERNS )) || [[ -n "${BD_TEST_BIN:-}" ]] && return 0
  local base
  base=$(git -C "$REPO" merge-base HEAD main 2>/dev/null) || return 0
  # Not grep -q: it would exit at the first match, and git's SIGPIPE would fail the pipeline.
  { git -C "$REPO" diff --name-only "$base"; git -C "$REPO" ls-files --others --exclude-standard; } \
    | grep -E "$TRACKER_RE" >/dev/null
}
bold "bd $BD_VERSION"
if ! tracker_tests_wanted; then
  unset BD_TEST_BIN
  note "SKIPPING the orchestrator tests that need a tracker: nothing they cover changed since main (--all runs them)"
elif bd=$(find_bd); then
  export BD_TEST_BIN=$bd
  note "using $bd (sha256 ok)"
else
  [[ -z "${BD_TEST_BIN:-}" ]] || failed+=(bd-bin)
  unset BD_TEST_BIN
  note "SKIPPING the orchestrator tests that need a tracker: no verified bd$( (( OFFLINE )) && echo ' (--offline)')"
fi

# ---------------------------------------------------------------- unit tests
bold "unit tests (tests/test_*.py, orchestration/tests/test_*.py)"
if python3 tests/runner.py "${args[@]}"; then :; else failed+=(unit-tests); fi

report_shellcheck

echo
if (( ${#failed[@]} )); then
  bold "FAILED: ${failed[*]}"
  exit 1
fi
bold "all passed"
