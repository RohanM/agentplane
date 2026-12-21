# 0035: pstack and in-container subagents for every pi agent

Date: 2026-12-19 · Status: proposed (built off-host while the operator slept; PR for review). **Extends 0033**
(the skill library) with a standard set every pi agent gets, whatever its profile lists.

## Context
The operator asked for pstack (github.com/cursor/plugins, `pstack/`, MIT, Lauren Tan) as part of every
agent's standard skills: not curated, but with pi extended by the minimum it needs for nearly all of pstack
to work. They added: "Sometimes we just want one sandbox with 10 agents in it", meaning pi's own
subagents inside one container, not agentplane spawns.

pstack is written for Cursor. Its skills name Cursor's tools (`Task` for subagents, `AskQuestion`, a todo
list, `Grep`) and paths (`~/.cursor/`), and it ships an adapter for Claude Code
(`docs/harness/claude-code.md`) that maps those names. What a pi agent lacked: subagents and a todo list.
pi 1.10.0 (pinned) ships both as example extensions in its npm package: `examples/extensions/subagent`
(separate `pi` processes, single, parallel or chained) and `examples/extensions/todo.ts`.

Read or measured 2026-12-19:
- 59 of pstack's 60 skills set `disable-model-invocation: true`. pi leaves those out of the system prompt
  (they run by `/skill:<name>`, or when a skill points to another's `SKILL.md`), so the prompt grows by one
  skill (`setup-pstack`) and one line.
- Skills link to each other and to `docs/` by relative path (`../<name>/SKILL.md`, `../../docs/...`).
- The subagent extension starts each subagent by re-running pi's own script with only `--model`: without
  agentplane-pi's provider, Claude bridge or skills.
- With `--no-session`, each subagent still sends its own `x-opencode-session`, and the parent keeps one
  stable id (pi-ai sends it whenever the process has a session id, which an in-memory session has).
  Measured against a stub on the real pi; `tests/test_pi_subagents.py`. So OpenCode Go sees one
  conversation per process, and no gateway change is needed for its routing and caching.
- pi-claude-bridge passes pi's tools, extension tools included, to Claude Code, so Claude agents get the
  subagent and todo tools too.

## Decision
- **pstack is vendored whole** into `images/pi/pstack/` by `bin/vendor-pstack <commit>` (upstream's
  `skills/`, `docs/`, `agents/`, `README.md`, `LICENSE`, unchanged; not `automations/`, which are Cursor's)
  and baked into the image at `/opt/agentplane/pstack`. `bin/vendor-pstack --check` re-downloads the commit
  in `UPSTREAM.md` and fails on any difference. agentplane's additions sit outside that tree.
- **Every pi agent gets a standard set** from `agentplane-pi`, whatever its profile's `skills:` lists:
  `--skill /opt/agentplane/pstack/skills`; one appended system-prompt line pointing at the pi adapter
  (`images/pi/pstack-pi.md`, installed as `pstack/docs/harness/pi.md`, modelled on pstack's Claude Code
  adapter); pi's `todo` extension; and pi's `subagent` extension.
- **Subagents are pi processes in the agent's container.** The image applies `images/pi/subagent.patch`
  to pi's own copy of the extension at build time, so a pi upgrade that changes it fails the build. The
  patch: start subagents through `agentplane-pi` (same provider, bridge, skills; the parent's current model
  is passed, as upstream does) with `AGENTPLANE_SUBAGENT=1`, which leaves the subagent extension out, so
  subagents don't nest; read agents from `/opt/agentplane/subagents` (`general-purpose`, `explore`
  read-only, and pointers to pstack's `poteto-agent` and `comment-sicko`); allow 10 tasks per call; run as
  many at once as `AGENTPLANE_SUBAGENTS`.
- **A profile key `subagents`** (1 to 10; default 4 for pi, none for zeroclaw) sets that number. It isn't a
  power in ADR 0032's sense: subagents share the agent's memory, pids, network, gateway key and budget, which
  are. The Claude profiles use 4 too, though each Claude subagent also runs a Claude Code process: 4 of
  those may not fit in 2g (see Memory).

## Consequences
- No new privilege: a subagent is the agent itself in another process. Its model calls use the agent's key
  and count against the agent's budget; `agentctl ps` shows them as the agent's. agentctl, the broker and
  ADR 0032's limits (`MAX_AGENTS`, `spawn_max`) don't see subagents.
- Third-party instructions now reach every pi agent. They are prompts, as ADR 0033's skills are; they can't
  widen the sandbox. Review `bin/vendor-pstack`'s diff before each update.
- `tests/run.sh` installs the pinned Node (`versions.env` `NODE_*`) and pi to run `test_pi_subagents.py`
  (~200 MB cached per lockfile, ~15 s).
- Memory: TODO. The figures are guesses (OpenCode subagent ~100-150 MiB, Claude ~300-400 MiB each). Measure
  with `agentctl ps` while an agent runs a parallel `subagent` call, then size `memory` with `subagents`. A
  sandbox with 10 OpenCode subagents probably needs `memory: 3g` or more.
- TODO: Claude subagents share one `CLAUDE_CONFIG_DIR` (the agent's state volume), so several Claude Code
  processes write its files at once. Unverified whether that collides; check with host check 2 on a Claude
  profile (`pi-claude`), and give each subagent its own config directory if it does.
- Follow-up, not built: `agentctl ps` per conversation (log `x-opencode-session` in the gateway's access
  log; ADR 0014's "One CTX per conversation"). Today a parent and its subagents share one row.
- Host checks (after rebuilding the pi image, `agentctl recreate` per pi agent):
  1. `sudo docker exec pi-<agent> ls /opt/agentplane/pstack/skills | wc -l` prints 60, and
     `.../docs/harness/pi.md` exists.
  2. `echo 'Use the subagent tool: run three general-purpose subagents in parallel, each replying with its job
     number (1, 2, 3). Report their answers.' | sudo -u agentplane agentctl run <agent>` answers with three.
  3. `agentctl ps` during that run, for memory.
  4. `echo '/skill:unslop Tighten: "In order to be able to proceed, we need to"' | ... run <agent>`.
