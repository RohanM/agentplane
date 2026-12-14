# Plan: self-hosting MVP

Date: 2026-12-14 · Status: steps 0–6 built (not yet run on the host); next: [next-session.md](next-session.md)

**Goal:** agents on agentplane can develop agentplane. A task is picked from the tracker. An agent gets
a checkout, does the work and runs the tests. The change comes back as git commits for review, and the
operator merges and deploys. Deploying stays a human step: it needs sudo, and the sandbox can't run
Docker or gVisor.

**Out of scope for the MVP:**
- **Workflows and pipelines** (e.g. [Open Factory Spec](https://github.com/warpdotdev/open-factory-spec)).
  They may well live outside agentplane and be built on top of it. Don't design them in yet.
- **Agents spawning agents** (Phase 7).
- **GitHub pull requests** (later, Phase 7). Git bundles come first.

## Decisions (2026-12-14)
- Work comes back as **git bundles**, fetched into a quarantine ref. No `.git` directory from an agent
  is ever used.
- **The tracker lives on the host** first, used by the operator and the orchestrator. Agents get one task
  as their prompt. Later, agents reach it through the gateway (`beads-mcp`).
- **The orchestrator runs as the operator**, calling `sudo -u agentplane agentctl`. That needs no new
  privileges.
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
- [x] `tests/run.sh`: 117 tests, ~25 s, offline-capable. shellcheck on every script; `render.py` unit
  tests; `agentctl` with stub docker/systemctl/sudo, asserting after every test that no secret reaches
  argv, hardening flags are present, and sudo calls match the sudoers file; bundles, agent-fetch,
  kill-all, claude-token, tasks-setup; gateway configs validated with the pinned binary
- [ ] Host smoke tests (`tests/smoke.sh`): what needs root, docker or gVisor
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
- [x] `bin/tasks-setup` (pinned `bd`, metrics off, data in `~/.local/share/agentplane/tasks`, no hooks)
  and `bin/tasks` (the wrapper)
- [x] Seed: `lib/tasks/seed.json`, 46 issues with dependencies (merged steps seeded as closed)
- [h] `bin/tasks-setup --seed`, then `bin/tasks ready --exclude-type epic`

### 6. Orchestrator for one task (ADR 0026) — merged
- [x] `bin/orchestrate`: claim a ready `agent`-labelled issue, spawn `t-<id>` (pi-dev), bundle-in, `agentctl
  run --in agentplane`, agent-fetch, comment + `awaiting-review` (or reopen with `failed`), destroy
- [ ] Flaky test: `test_agentctl.KillAll.test_kill_all_and_resume` fails ~1 run in 3 under parallel load
- [h] First real task (commands in ADR 0026)

### 7. Two-stage pipeline (after 6)
- [ ] Implementer agent, then the reviewer agent on the result, then the operator

## Parallel work
Branches from wave 1 are built by subagents, each in its own worktree. Each one is merged after review.
A branch with a design choice that needs the operator is held, and its questions go in
[open-questions.md](open-questions.md). ADR numbers are assigned per branch to avoid collisions:
0020 bundles, 0021 dev image, 0022 tests, 0023 kill-all, 0024 F1–F3, 0025 tracker.
