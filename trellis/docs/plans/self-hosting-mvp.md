# Plan: self-hosting MVP

Date: 2026-12-14 · Status: done 2026-12-18. Steps 0–7 are built and on `main`. The unticked items below are
still open. What has run on the host is in README's [On the host](../../README.md#on-the-host) table, not in
the `[h]` marks here. The operator quiz (2026-12-14) is recorded in the ADRs it affected; the quiz itself is in
git history (`git show e0da3a3:docs/plans/next-session.md`).

**Goal:** agents on agentplane can develop agentplane. A task is picked from the tracker. An agent gets
a checkout, does the work and runs the tests. The change comes back as git commits for review, and the
operator merges and deploys. Deploying stays a human step: it needs sudo, and the sandbox can't run
Docker or gVisor.

**Out of scope for the MVP:**
- **General workflows** (e.g. [Open Factory Spec](https://github.com/warpdotdev/open-factory-spec)).
  Don't design them in yet. The one pipeline in scope is step 7, on the orchestration side of the boundary.
- **Agents spawning agents** (Phase 7).
- **GitHub pull requests** (later, Phase 7). Git bundles come first.

## Decisions (2026-12-14)
- Work comes back as **git bundles**, fetched into a quarantine ref. No `.git` directory from an agent
  is ever used.
- **The tracker lives on the host** first, used by the operator and the orchestrator. Agents get one task
  as their prompt. Later, agents reach it through the gateway (`beads-mcp`).
- **The orchestrator runs as the operator**, calling `sudo -u agentplane agentctl`. That needs no new
  privileges.
- **Boundary:** agentplane runs sandboxed agents (agentctl, gateway, profiles, bundles, kill switch).
  Orchestration decides what they work on (tracker, orchestrate, review states, pipelines), uses only
  `agentctl` and `agent-fetch`, and agentplane knows nothing about issues or tasks. Same repo for now.
- **Reviewed work merges into `main` without waiting for the operator** (step 7). Accepted risk, to be
  tightened later: Opus is the only gate before agent-written code runs on the host.
- **`agentctl` is split** into `lib/agentctl/*.sh` (done, 0df51ea), so parallel work conflicts less.

## Steps
Status: `[ ]` not started, `[~]` in progress (branch), `[x]` done (on main), `[h]` needs the operator.

### 0. Groundwork
- [x] Split `bin/agentctl` into `lib/agentctl/` (0df51ea)
- [h] Deploy what's on main: `install.sh`; `bin/claude-token`; `spawn pi-claude`; `run`; `recreate pi`
  and `recreate assistant` (ADR 0017, 0019 checks)

### 1. Git in and out of agents (ADR 0020) — merged
- [x] `agentctl bundle-in <agent> <repo> < x.bundle`: clone (or update `refs/remotes/operator/*`) inside
  the container
- [x] `agentctl bundle-out <agent> <repo> > x.bundle`, and `bin/agent-fetch <agent> <repo>` (run by you):
  verify, fsck in a scratch repo, then fetch into `refs/agents/<agent>/*`
- [h] Try it on the host (checklist in ADR 0020)

### 2. A dev profile that can test agentplane (ADR 0021) — merged (cfb460c)
- [x] The shared pi image gains `shellcheck`, `python3-yaml` and the pinned `agentgateway` (`agw-validate`);
  profile `pi-dev`; the pi image tag now hashes its build args
- [x] Agent-facing instructions: `docs/sandbox-dev.md` (not an AGENTS.md, which would hide CLAUDE.md from pi)
- [h] Build and try it: `spawn pi-dev dev`, then the checks in `docs/sandbox-dev.md`

### 3. Tests (ADR 0022) — merged
- [x] Coverage review (table in ADR 0022)
- [x] `tests/run.sh`: 117 tests, ~25 s at the time (184 after step 7), offline-capable. shellcheck on every script; `render.py` unit
  tests; `agentctl` with stub docker/systemctl/sudo, asserting after every test that no secret reaches
  argv, hardening flags are present, and sudo calls match the sudoers file; bundles, agent-fetch,
  kill-all, claude-token, tasks-setup; gateway configs validated with the pinned binary
- [h] Host smoke tests (`tests/smoke.sh`): what needs root, docker or gVisor
- [h] Wire the dev profile to run it: try `tests/run.sh` inside a `pi-dev` agent

### 4. Safety before unattended work
- [x] `agentctl kill-all` / `resume` (ADR 0023): kill file, SIGKILL agents and gateway, units disabled,
  fixed deny-all gateway config; spawn/recreate/up refused until `resume`
- [h] Try it on the host (checklist in ADR 0023)
- [x] Review findings F1–F3 (ADR 0024): units `Requires=` the firewall and check its rules before
  starting; atomic firewall apply; MCP tools denied by default; Telegram route needs the agent's key
  (ZeroClaw only), and at most one Telegram agent for now
- [h] Deploy and check on the host (checklist in ADR 0024); `recreate assistant` for the Telegram auth
- [x] Review findings F4–F15 (ADR 0027): install checks, gVisor/base pins, gateway swap, destroy order,
  config lock, render.py hardening, cacheWrite; F9, F10, F14 need the operator
- [h] Deploy and check (ADR 0027's host list)

### 5. Tracker on the host (ADR 0025) — merged
- [x] `orchestration/bin/tasks-setup` (pinned `bd`, metrics off, data in `~/.local/share/agentplane/tasks`, no hooks)
  and `orchestration/bin/tasks` (the wrapper)
- [x] Seed: 46 issues with dependencies (merged steps seeded as closed); removed 2026-12-18 (ADR 0025)
- [h] `orchestration/bin/tasks-setup`, then `orchestration/bin/tasks ready --exclude-type epic`

### 6. Orchestrator for one task (ADR 0026) — merged
- [x] `orchestration/bin/orchestrate`: claim a ready `agent`-labelled issue, spawn `t-<id>` (pi-dev), bundle-in, `agentctl
  run --in agentplane`, agent-fetch, comment + `awaiting-review` (or reopen with `failed`), destroy
- [x] Flaky test: `test_agentctl.KillAll.test_kill_all_and_resume` fails ~1 run in 3 under parallel load
- [h] First real task (commands in ADR 0026)

### 6a. Draw the boundary (before 7)
- [x] ADR 0028: the agentplane / orchestration boundary and its contract
- [x] Move orchestration into its own directory: `bin/orchestrate`, `bin/tasks`, `bin/tasks-setup`,
  `lib/tasks/seed.json`, their tests; update `tests/run.sh`, README, architecture doc, ADR 0025/0026 paths
- [x] `agentctl status --json` (`lib/agentctl/commands.sh`); orchestrate stops parsing the text output
- [x] Move the project-specific settings (repo name, prompt, check commands) into an orchestration config;
  orchestrate stops reading `profiles/` and copying agentctl's name rule where `agentctl` can answer

### 7. Review and merge (ADR 0030; after 6a)
- [x] `agentctl notify` (ADR 0029): generic text from stdin, sent through the gateway to the operator's
  chat. Design needed: only ZeroClaw agent keys may use the Telegram route now (ADR 0024), and the chat ID
  comes from the site config. Touches `bin/agentctl`, `lib/agentctl/`, `bin/render.py`,
  `gateway/config.template.yaml`, tests
- [x] Reviewer: a second sandboxed agent on Opus (`pi-claude`) gets the implementer's branch, reviews it,
  commits fixes, runs the checks, and returns a verdict. The implementer's summary is passed as untrusted
- [x] Merge: approved and checks pass → fast-forward the operator's `main` (only if the tree is clean and it
  is a fast-forward), close the issue, notify with issue id, outcome and commit range only. Otherwise
  hold for the operator and notify. No push (assumed)
- [x] Notes: the reviewer may return a short note for a next run; orchestrate appends it to the issue's
  notes, never through argv (TODO: check `bd` takes notes from a file). Implementer output never goes there
- [x] Unchanged: failure reopens with `failed`; no commits goes to the operator; a failed destroy warns
- [ ] Decide at design time: orchestrate, agent-fetch and `bin/tasks` run from the operator's clone, so
  merged changes to them run on the host at the next run, with no deploy step. Recommended: run them from a
  checkout the operator updates by hand

### Follow-ups from the quiz
- [x] `install.sh`: exclude `/tests` from the rsync to `/opt/agentplane` (check that its profile check and
  nothing else needs them)
- [x] `install.sh`: exclude `/.claude` too (Claude Code's local worktrees there would be copied)
- [x] ADR 0025: results are comments, not `--append-notes`; notes are only for the reviewer's note
- [x] ADR 0027: record F14 (output left unfiltered), F10 (token stays in env), F5 (Debian packages not
  pinned until Phase 6)
- [x] Resource limits on helper containers (ADR 0031)
- [h] Before the repo goes public: check the tree and history for personal or site-specific details
- [ ] Check `bin/claude-token` for a truncated token on first real use (ADR 0022)

Unchanged by the quiz: one Telegram agent; tracker backups stay local until Phase 6; agents stay stopped
after `resume`; pi-dev keeps $5 / 200M tokens a day (check `agentctl ps` after the first task).

## State at 2026-12-14, after the merges
Everything above marked done is on `main`; step 7 and `tests/smoke.sh` have not run on the host.
- [h] `sudo ./install.sh`, `sudo -u agentplane agentctl up gateway` (new notify listener), then one
  orchestrated task with review (ADR 0029 and 0030 host checklists)
- [h] `sudo tests/smoke.sh`; reboot for the pending kernel
- [h] History review (followups): no secrets; the author email, the operator's old login name and home paths
  remain in git history (removed from the tree). Decide before publishing
- [ ] Decide: a separate checkout for orchestration; a sealed reviewer (it runs the implementer's code
  while holding the Claude token); re-running checks outside the reviewer's word (ADR 0030)

## Order of work (proposed)
1. **Deploy what's on main** (operator; steps in README's [On the host](../../README.md#on-the-host)),
   including one orchestrated task with today's behaviour. Nothing since ADR 0016 has run on the host.
2. **Fix the flaky test** `test_agentctl.KillAll.test_kill_all_and_resume`: step 7 merges on passing tests.
3. **6a**, the boundary.
4. **7**, notify first, then the reviewer and the merge.
5. Host smoke tests (`tests/smoke.sh`) and the follow-ups, as they fit.

## Parallel work
Branches from wave 1 are built by subagents, each in its own worktree. Each one is merged after review.
A branch with a design choice that needs the operator is held, and its questions went in
`docs/plans/open-questions.md` (answered in the ADRs; deleted 2026-12-18, in git history at e0da3a3).
ADR numbers are assigned per branch to avoid collisions:
0020 bundles, 0021 dev image, 0022 tests, 0023 kill-all, 0024 F1–F3, 0025 tracker.
