# 0037: Retire `orchestration/` and the `bd` tracker

Date: 2026-12-20 · Status: accepted. **Supersedes 0025 and 0026.** **Amends 0028 and 0030**: their
`orchestration/` side is gone; the boundary (0028) and the verdict (0030) live on in the `orchestrate`
skill (ADR 0032 step 5).

## Context
ADR 0032 rebuilt the operator-run orchestrator (`orchestration/bin/orchestrate`, ADR 0026, 0030) as a pi
skill, `images/pi/skills/orchestrate`. It kept `orchestration/` "until the skill has run on the host".
The skill has now run twice. PR #1 (2026-12-19) and PR #3 (2026-12-20) came from `agents/lead/<slug>`
branches, and the App opened and merged each one after the required `tests` check passed. PR #3 ran under
the rulesets as now set up.

The skill takes its issue on stdin, so nothing reads the `bd` tracker (ADR 0025). The tracker's store on
the host last changed on 2026-12-15. The tracker tests were also the slowest part of the suite: about
55 s of a 75 s run (ADR 0022), and CI runs them on every pull request.

## Decision
Remove `orchestration/` entirely: `bin/orchestrate`, `bin/tasks`, `bin/tasks-setup`, their tests, and the
project config and prompts. The skill keeps its own copies of the prompts in `references/`.

Remove the `BD_*` pins from `versions.env`, and the `bd` download from `tests/run.sh`. `tests/run.sh
--all` only added the tracker tests, so the flag goes too. CI runs `tests/run.sh --strict`.

Issues come from the operator, one per `agentctl run lead < issue.md` (README, "Agents working an issue").
A tracker behind the gateway (the MVP plan's `beads-mcp`) is not planned. If one is wanted later, it gets
its own ADR, and git history has the old scripts.

## Consequences
- `tests/run.sh` is the one check, before committing and before merging (CLAUDE.md).
- The operator's tracker data in `~/.local/share/agentplane/tasks` is left alone. Deleting it is the
  operator's call.
- `install.sh` and `tests/smoke.sh` no longer exclude `/orchestration`, because there is nothing to
  exclude. An install never copied it.
- ADRs 0025, 0026, 0028 and 0030 stay as history. Paths in them under `orchestration/` no longer exist.
