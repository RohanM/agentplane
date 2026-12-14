# shellcheck shell=bash disable=SC2034  # SC2034: the variables are used by the scripts that source this
# Shared by bin/tasks and bin/tasks-setup (ADR 0025). Sourced, not run. Needs REPO_DIR set.
# Everything lives under one directory owned by the operator, outside the repo, so removing it undoes it all:
#   $TASKS_HOME/bin/bd-<version>   the pinned bd binary (not on PATH; use bin/tasks)
#   $TASKS_HOME/.beads/            the tracker (embedded Dolt), BEADS_DIR
#   $TASKS_HOME/backup/dolt/       Dolt-native backup (bin/tasks backup sync)
#   $TASKS_HOME/backup/issues.jsonl  JSONL export (bin/tasks export -o …), for reading and diffing

# shellcheck source=SCRIPTDIR/../../versions.env
source "$REPO_DIR/versions.env"

TASKS_HOME="${AGENTPLANE_TASKS_HOME:-${XDG_DATA_HOME:-$HOME/.local/share}/agentplane/tasks}"
BD_BIN="$TASKS_HOME/bin/bd-${BD_VERSION#v}"
TASKS_BACKUP="$TASKS_HOME/backup"
TASKS_PREFIX=ap

# The tracker is found through BEADS_DIR, never by walking up from the working directory.
export BEADS_DIR="$TASKS_HOME/.beads"
# bd sends anonymous usage metrics by default; DO_NOT_TRACK turns them off (bin/tasks-setup also persists
# `bd metrics off`). Never let bd migrate a store's schema unasked (1.4.0 was one-way).
export DO_NOT_TRACK=1
# bd's default actor is the git user.name of the working directory's repo, else $USER: pin it so it doesn't
# depend on where bin/tasks runs. The orchestrator sets its own (ADR 0025).
export BEADS_ACTOR="${BEADS_ACTOR:-$(id -un)}"
unset BD_ALLOW_MIGRATE BD_ALLOW_REMOTE_MIGRATE
