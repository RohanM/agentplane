#!/usr/bin/env bash
# Fills a running Tendril with a small demo: two goals, nine tasks with
# blockers, one question for the operator, one task in review, one failure,
# and some comments. Needs curl and jq.
set -euo pipefail

base="${1:?usage: scripts/seed.sh <base-url> <login>, such as http://127.0.0.1:7777 you@example.com}"
login="${2:?usage: scripts/seed.sh <base-url> <login>, a login tendril serve was given with --allow-login}"
base="${base%/}"

post() {
  curl -fsS -X POST -H 'content-type: application/json' -H "Tailscale-User-Login: $login" --data "$2" "$base$1"
}

goal() {
  post /api/goals "$(jq -n --arg title "$1" --arg charter "$2" \
    '{title: $title, charter: $charter, gardener_profile: "gardener"}')" | jq -r .id
}

# task <goal> <title> <brief> [blocker...]
task() {
  local goal=$1 title=$2 brief=$3
  shift 3
  post /api/tasks "$(jq -n --arg goal "$goal" --arg title "$title" --arg brief "$brief" \
    --args '{goal: $goal, title: $title, brief: $brief, profile: "sprout", blocked_by: $ARGS.positional}' \
    "$@")" | jq -r .id
}

proposed() {
  post /api/tasks "$(jq -n --arg goal "$1" --arg title "$2" --arg brief "$3" \
    '{goal: $goal, title: $title, brief: $brief, profile: "sprout", proposed: true}')" >/dev/null
}

run() {
  post "/api/tasks/$1/commands" "$2" >/dev/null
}

claim() {
  run "$1" "$(jq -n --arg agent "$2" '{kind: "Claim", agent: $agent, run: ("run-" + $agent)}')"
}

comment() {
  local kind=tasks
  [[ $1 == G-* ]] && kind=goals
  post "/api/$kind/$1/comments" "$(jq -n --arg body "$2" '{body: $body}')" >/dev/null
}

version=$(goal "Add a --version flag to Trellis" \
  "trellis --version prints the version from Cargo.toml and the git commit it was built from.
CI fails if the flag stops working.")

read_version=$(task "$version" "Read the version at build time" \
  "Add a build script that records CARGO_PKG_VERSION and the short git commit, and expose both as constants.")
print_flag=$(task "$version" "Print the version with --version" \
  "Wire --version into the CLI parser so it prints \"trellis <version> (<commit>)\" and exits 0." "$read_version")
ci_check=$(task "$version" "Check --version in CI" \
  "Add a CI step that runs the built binary with --version and fails unless the output matches the tag." "$print_flag")
task "$version" "Document --version in the README" \
  "Add the flag to the usage section of the README." "$print_flag" >/dev/null
proposed "$version" "Print the version in trellis status --json" \
  "Found while wiring --version: status --json should carry the same version string."

claim "$read_version" sprout-3
comment "$read_version" "The commit comes from git rev-parse --short HEAD. A tarball build has no .git, so it falls back to \"unknown\"."
run "$read_version" '{"kind": "Finish", "outcome": "Merged as a build script and two constants. Tarball builds print \"unknown\" for the commit."}'
claim "$print_flag" sprout-4
run "$print_flag" '{"kind": "SubmitForReview", "branch": "version-flag", "pr": "https://github.com/example/trellis/pull/41"}'
comment "$print_flag" "Ready for review. clap's built-in version flag could not show the commit, so this prints it by hand."
comment "$version" "Keep the output format stable. Scripts will parse it."

backups=$(goal "Keep the nightly backups healthy" \
  "Every nightly backup of tendril.db restores cleanly, and the operator hears within a day when one does not.")

snapshot=$(task "$backups" "Snapshot the current backup layout" \
  "List what the timer writes, where, and how big each file is. Change nothing.")
restore=$(task "$backups" "Write a restore check" \
  "Write scripts/restore-check.sh: restore the newest backup into a temp dir and run PRAGMA integrity_check." "$snapshot")
task "$backups" "Run the restore check after each backup" \
  "Chain the restore check onto the backup timer and alert the operator when it fails." "$restore" >/dev/null
offsite=$(task "$backups" "Decide where off-host copies go" \
  "Pick a destination for copies off the host and write down why." "$snapshot")
rotate=$(task "$backups" "Delete backups older than 30 days" \
  "Remove nightly backups older than 30 days, keeping the first of each month." "$snapshot")

claim "$snapshot" sprout-5
run "$snapshot" '{"kind": "Finish", "outcome": "Nightly .backup files in /var/lib/tendril/backups, about 4 MB each, 41 of them."}'
claim "$restore" sprout-6
comment "$restore" "integrity_check takes about a second on a 4 MB file, so this can run every night."
claim "$offsite" sprout-7
run "$offsite" "$(jq -n '{kind: "Ask", on: "Operator", question: "Should off-host copies go to the NAS or to B2? The NAS is free but sits in the same house. B2 costs about $0.01 a month at this size."}')"
claim "$rotate" sprout-8
run "$rotate" '{"kind": "Fail", "reason": "find -mtime +30 also matched the newest backup on the test volume, whose mtime was wrong after a restore. Stopped before touching real backups."}'
comment "$backups" "The restore check matters more than the rotation. Do it first."

echo "Seeded $version and $backups at $base"
