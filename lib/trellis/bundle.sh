# shellcheck shell=bash
# agentctl library, sourced by bin/agentctl (never run directly). Git in and out of an agent's /workspace
# as bundles (ADR 0020): bundle-in, bundle-out. Uses running_agent from workspace.sh.

# Both commands run git inside the agent's own container (docker exec, as its uid 10001, under gVisor),
# like push/pull (ADR 0013). The script is fixed; the only values that reach docker are the validated
# agent and repo names, as positional arguments. The bundle itself travels on stdin/stdout only.

# bundle-in: a new repo is created at /workspace/<repo>: every branch in the bundle becomes a local branch
# and also refs/remotes/operator/<branch>, tags are copied, and main (else master, else the first branch)
# is checked out. Commits are attributed to the agent (repo-level user.name/email: HOME is a tmpfs).
# If /workspace/<repo> is already a repo, only refs/remotes/operator/* are updated: the agent's branches,
# tags and working tree are never touched. Anything else at that path is refused.
# The bundle is spooled to a file in /workspace (disk; /tmp is a tmpfs that counts against the agent's
# memory) and removed afterwards: git fetch and bundle verify take a bundle file.
# shellcheck disable=SC2016  # a fixed script for sh -c: its $variables expand inside the container
BUNDLE_IN_SH='set -eu
agent=$2 dest=/workspace/$1 created=
tmp=$(mktemp /workspace/.agentplane-bundle-in.XXXXXX)
# `git bundle verify` always prints "<file> is okay"; keep its output for failures only.
verify() { out=$(git -C "$dest" bundle verify --quiet "$tmp" 2>&1) || { printf "%s\n" "$out" >&2; exit 3; }; }
cleanup() { rc=$?; rm -f "$tmp"; if [ "$rc" -ne 0 ] && [ -n "$created" ]; then rm -rf "$dest"; fi; }
trap cleanup EXIT
cat >"$tmp"
[ -s "$tmp" ] || { echo "empty bundle on stdin" >&2; exit 3; }
if [ -e "$dest" ] || [ -L "$dest" ]; then
  if [ ! -d "$dest" ] || [ -L "$dest" ] \
     || [ "$(git -C "$dest" rev-parse --show-toplevel 2>/dev/null)" != "$dest" ]; then
    echo "$dest exists and is not a git repository: refusing (move it away first)" >&2; exit 3
  fi
  verify
  git -C "$dest" fetch -q --no-tags "$tmp" "+refs/heads/*:refs/remotes/operator/*"
  echo "updated $dest: refs/remotes/operator/* (local branches and working tree untouched)"
  git -C "$dest" for-each-ref --format="  %(refname:short) %(objectname:short)" refs/remotes/operator/
  exit 0
fi
mkdir "$dest"; created=1
git init -q -b main "$dest"
verify
git -C "$dest" fetch -q --no-tags --update-head-ok "$tmp" \
  "+refs/heads/*:refs/heads/*" "+refs/heads/*:refs/remotes/operator/*" "+refs/tags/*:refs/tags/*"
branch=
for b in main master; do
  if git -C "$dest" show-ref -q --verify "refs/heads/$b"; then branch=$b; break; fi
done
[ -n "$branch" ] || branch=$(git -C "$dest" for-each-ref --count=1 --format="%(refname:lstrip=2)" refs/heads/)
[ -n "$branch" ] || { echo "the bundle has no branches (name them: git bundle create - main)" >&2; exit 3; }
git -C "$dest" symbolic-ref HEAD "refs/heads/$branch"
git -C "$dest" reset -q --hard
git -C "$dest" config user.name "$agent"
git -C "$dest" config user.email "$agent@agentplane.invalid"
echo "cloned into $dest, on $branch; branches:"
git -C "$dest" for-each-ref --format="  %(refname:short) %(objectname:short)" refs/heads/'

# bundle-out: every local branch of /workspace/<repo> (`--branches`: no HEAD, tags or remote refs), as one
# complete bundle on stdout. Untrusted agent output (ADR 0020): fetch it with bin/agent-fetch.
# shellcheck disable=SC2016  # a fixed script for sh -c: its $variables expand inside the container
BUNDLE_OUT_SH='set -eu
dest=/workspace/$1
if [ ! -d "$dest" ] || [ "$(git -C "$dest" rev-parse --show-toplevel 2>/dev/null)" != "$dest" ]; then
  echo "$dest is not a git repository" >&2; exit 3
fi
git -C "$dest" bundle create -q - --branches'

cmd_bundle_in() {
  [[ $# -eq 2 ]] || die "usage: agentctl bundle-in <agent> <repo> < repo.bundle"
  [[ ! -t 0 ]] || die "give the bundle on stdin: git bundle create - main | agentctl bundle-in $1 $2"
  valid_name "$2"
  local c; c=$(running_agent "$1")
  docker exec -i "$c" sh -c "$BUNDLE_IN_SH" sh "$2" "$1" \
    || die "bundle-in to $c:/workspace/$2 failed (see above)"
}

cmd_bundle_out() {
  [[ $# -eq 2 ]] || die "usage: agentctl bundle-out <agent> <repo> > repo.bundle"
  [[ ! -t 1 ]] || die "redirect the bundle to a file: agentctl bundle-out $1 $2 > repo.bundle"
  valid_name "$2"
  local c; c=$(running_agent "$1")
  docker exec "$c" sh -c "$BUNDLE_OUT_SH" sh "$2" </dev/null \
    || die "bundle-out from $c:/workspace/$2 failed (see above)"
  echo "agentctl: untrusted agent output: fetch it with bin/agent-fetch, into refs/agents/$1/* (ADR 0020)" >&2
}
