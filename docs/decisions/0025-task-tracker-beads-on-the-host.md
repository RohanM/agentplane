# 0025: Task tracker on the host: Beads (`bd`)

Date: 2026-12-14 · Status: accepted (built and dry-run off-host; not yet set up by the operator). **Amended by 0028:** the files moved to `orchestration/`. **Amended by 0026 and 0030:** results are comments; only the reviewer's note goes into notes.

## Context
The self-hosting MVP (plan step 5) needs a tracker that the operator uses by hand and the orchestrator
(step 6) drives from a script. Agents don't touch it yet; later they reach it through the gateway with
`beads-mcp`. We picked [Beads](https://github.com/gastownhall/beads) (`bd`; MIT, Go). Checked against the
v1.4.0 tag and its release (2026-12-10):

- **Storage.** Embedded mode is the default (`bd init`): Dolt runs in-process, data in `.beads/embeddeddolt/`,
  single writer, enforced by a file lock. Server modes exist (`--server`, `--proxied-server`) for several
  writers. (README "Storage Modes"; docs/architecture/dolt.md "Embedded Mode", "Lock Contention".)
- **Sync and backup.** Cross-machine sync is `bd dolt push/pull` to a Dolt remote; a `git+ssh://` remote can
  point at the project's own git repo, where Dolt stores its data under `refs/dolt/data`, apart from
  branches and tags. `.beads/issues.jsonl` is an export, "not the source of truth or a backup". Restorable
  backups are `bd backup init <path|url>` / `bd backup sync` / `bd backup restore`. (README; dolt.md "Dolt
  Remotes", "Backup Commands Reference".) On a fresh project in a git repo, `bd init` saves the repo's
  `origin` as `sync.remote`, so the first `bd dolt push` publishes to it (dolt.md "Contributor Onboarding").
- **Agent integrations.** `bd init` writes `AGENTS.md` and installs Claude Code, Codex and Cursor
  integrations unless given `--skip-agents` or `--stealth` (README "Quick start"). `--stealth` sets
  `no-git-ops: true`: bd runs no git commands and installs no git hooks; it doesn't stop Dolt network sync
  (README "Git-Free Usage"). `BEADS_DIR` points bd at a `.beads/` directory without repo discovery.
- **1.4.0 is a one-way schema migration** from 1.3.x, refused until `bd migrate schema` is run; never let
  an agent run it or set `BD_ALLOW_MIGRATE`/`BD_ALLOW_REMOTE_MIGRATE` (v1.4.0 release notes).
- **Installs:** Homebrew, npm `@beads/bd`, an install script that always takes the latest release, or
  `go install …@latest` (installation.md). Release archives come with `checksums.txt`; manual installs
  should check it (README "Security And Verification").
- **Found while testing, not in the docs we were pointed at:** bd sends **anonymous usage metrics by
  default** (`bd metrics`: command names, version, OS, a machine-derived ID, to
  `gastownhall-eventsapi.com`). `bd metrics off` or `DO_NOT_TRACK=1` turns them off. bd also writes
  `~/.config/bd/config.yaml`, `~/.dolt/config_global.json` (empty) and, with metrics on,
  `~/.beads/machine-id` and an event queue.

## Decision
- **Pinned release binary**, not brew/npm/the install script (those float). `versions.env` has
  `BD_VERSION`, `BD_ASSET` (linux amd64), `BD_SHA256` (the asset, from `checksums.txt`, recomputed on
  download) and `BD_BIN_SHA256` (the extracted binary, computed by us from the verified asset).
- **`orchestration/bin/tasks-setup`**, run by the operator as themself (no sudo), idempotent, with `--check`:
  1. downloads the asset into a fresh temp dir, checks both checksums, installs
     `~/.local/share/agentplane/tasks/bin/bd-1.4.0`. Not on `PATH`, so no other `bd` is shadowed;
  2. `bd metrics off` (and every call through our scripts sets `DO_NOT_TRACK=1`);
  3. creates the tracker in `~/.local/share/agentplane/tasks/.beads` (`BEADS_DIR`), embedded mode,
     prefix `ap`, with `bd init --stealth --skip-agents --skip-hooks`, run from that directory;
  4. sets `backup.enabled=false` (its default depends on whether the *working directory* has a git
     remote) and registers `…/tasks/backup/dolt` as the `bd backup` destination;
  5. with `--seed`, loads `orchestration/seed.json` once (below).
  `$AGENTPLANE_TASKS_HOME` overrides the location.
- **`orchestration/bin/tasks`** runs the pinned bd with `BEADS_DIR`, `DO_NOT_TRACK=1` and `BEADS_ACTOR` (default: your
  login) set, and the migrate variables unset. Every argument goes to bd unchanged. It's the operator's
  tool, not an `agentctl` path, and never runs as `agentplane`.
- **Data outside the checkout.** Not in `.beads/` in the repo: a tracker there is found by walking up from
  the working directory (worktrees, agent checkouts), and the repo goes into agents as bundles (ADR 0020).
  Outside it, bundles can't carry it, and agents can't see it until `beads-mcp` is set up deliberately.
- **No hooks, no agent files.** `--skip-agents` because those integrations would change Claude Code's
  behaviour in this repo (and AGENTS.md is read by every agent we send the repo to). `--stealth` because
  bd has no business running git: it would otherwise save the repo's GitHub `origin` as its sync remote.
  To use bd from Claude Code later, run `bd setup claude` deliberately, after reading what it installs.
- **Backups, by default local only:** `orchestration/bin/tasks backup sync` (a full Dolt backup, restorable with
  `bd backup restore`) and `orchestration/bin/tasks export -o …/tasks/backup/issues.jsonl` (JSONL, readable and
  diffable). Both are on the same disk, which protects against mistakes, not disk loss. No Dolt remote
  is added: off-host copies are the operator's choice (open question below). The orchestrator should run
  `backup sync` after each task.
- **Seed data**, as a `bd create --graph` plan (atomic, one Dolt commit): the plan's steps 0–7 under an
  epic, with steps 1–5 as epics of their own; `architecture.md` §8's open items; review findings F1–F15
  under step 4. `[~]` items are `in_progress` with `metadata.branch` (F1–F3: `review-f1-f3`); done items
  are left out. Blocking edges: orchestrator ← send-repo, fetch-bundle, install-bd, seed; pipeline ←
  orchestrator; "wire the dev profile to run tests" ← dev image, `tests/run.sh`. Each issue has an
  `external_ref` (`plan:6`, `review:2026-12-13:F4`, `arch8:keyhash`), and `plan:mvp` marks the seed as
  loaded. Labels: `plan`, `arch`, `finding`, and `operator` for human-only work.

## Daily use
```sh
orchestration/bin/tasks ready --exclude-type epic          # what can be worked on now (no open blockers)
orchestration/bin/tasks create "Title" -t task -p 2 -d "…" --parent ap-xyz --deps ap-abc   # ap-abc blocks the new one
orchestration/bin/tasks update ap-xyz --claim              # assign to you, in_progress
orchestration/bin/tasks close ap-xyz --reason "merged in 1a2b3c4"
orchestration/bin/tasks show ap-xyz; orchestration/bin/tasks blocked; orchestration/bin/tasks list --status in_progress
orchestration/bin/tasks label add ap-xyz agent             # let the orchestrator take it (below)
orchestration/bin/tasks backup sync                        # after a session
```

## Orchestrator (plan step 6)
Runs as the operator with `BEADS_ACTOR=orchestrator`, and only through `orchestration/bin/tasks … --json`:
- **Take work:** `orchestration/bin/tasks ready --claim --label agent --exclude-type epic --json` claims the first ready
  issue atomically and prints a JSON array (empty: nothing to do). Agent work is opt-in: only issues the
  operator labelled `agent`; never `operator` ones. Issue fields: `id`, `title`, `description`,
  `priority`, `labels`, `metadata`, `dependencies` (`bd schema` prints the JSON Schema).
- **Record the result:** `orchestration/bin/tasks update <id> --set-metadata agent=<name> --set-metadata
  bundle_ref=refs/agents/<name>/… --add-label awaiting-review --json`, and the run's summary as a
  **comment** from a file (`bd comments add -f`), never with `--append-notes`. It doesn't close the issue:
  the operator closes it after merging. (Amended 2026-12-14, operator quiz A3; as built in ADR 0026.)
  Notes are part of the next agent's prompt and comments aren't, so one run's untrusted output must not
  reach the notes. The one exception, planned for the review stage (plan step 7): a short, delimited
  note from the reviewer agent for a next run, appended by the orchestrator from a file, never through
  argv. The implementer's output never goes into notes.
- **On failure:** `orchestration/bin/tasks unclaim <id>` (back to open) and a comment, or leave it claimed for a look.
- **Single writer:** every bd call is a short process holding the file lock; concurrent calls waited for
  each other in testing (4 parallel `create`s all succeeded). No long-lived bd process.

## Consequences
- Undo: `rm -rf ~/.local/share/agentplane/tasks` and `~/.config/bd` (and `~/.dolt` if nothing else uses
  Dolt). Nothing in the repo, `/etc` or the operator's shell config changes.
- The tracker is per host and per operator account. A tracker for agents (`beads-mcp` behind the gateway)
  needs its own ADR: bd's server modes, who writes, and what an agent may change.
- Upgrades are deliberate: read the release notes, `backup sync`, bump all four pins, rerun
  `orchestration/bin/tasks-setup` (it never migrates). The old binary stays next to the new one.
- Verified off-host (2026-12-14, scratch HOME): download and checksums, setup and `--check` (second run
  all `ok`), seeding, `ready`/`blocked`/claim/unclaim/close/metadata, backup sync + restore into a fresh
  tracker, export, no network connections from init or seeding (`strace -e connect`), nothing written
  under the repo.
- **bd is slow: about 0.5 s a call, reads included** (measured 2026-12-18, bd 1.4.0, dev host). Starting
  the binary takes 0.07 s; the rest is the embedded Dolt store, which one `bd list` opens 9 times, each
  time taking its lock files and rewriting the manifest twice with an fsync (18 rewrites, 54 fsyncs; seen
  with strace). It costs about 0.7 s of CPU across many threads, so calls in parallel slow each other:
  1.05 s on average with 8 at once. None of bd's flags avoids it, and the tracker already has backups and
  git operations off. So: count bd calls in anything that loops (an orchestrator taking 10 steps spends
  5 s in bd), prefer one call that returns JSON to several that each return a field, and don't put bd
  behind anything latency-bound (an MCP tool an agent calls often) without measuring. The test suite
  skips its tracker tests unless they're relevant (ADR 0022). `TODO`: check whether a newer bd, or its
  server mode (one process, the store opened once), is faster; time `bd list` on a copied tracker.
- TODO: verify a `git+ssh://` Dolt remote through the operator's ssh host alias, if one is chosen.
- TODO: `bd ready --claim` holds the lock for one transaction; confirm under a real orchestrator loop.

## Open questions for the operator
Answered 2026-12-14 (operator quiz, `docs/plans/next-session.md`):
- Off-host backup (A4): **local only** until the Phase 6 host backups exist. The repo will be public, so
  tracker data goes into it in no form (no Dolt remote on GitHub, no committed JSONL export).
- `agent` as the opt-in label for the orchestrator (A10): **kept**, for now.
