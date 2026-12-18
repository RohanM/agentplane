# Open questions for the operator

Collected while building the self-hosting MVP ([plan](self-hosting-mvp.md)). Each item says which branch
or step it blocks, and what is assumed meanwhile.

**Answered 2026-12-14:** see [next-session.md](next-session.md#answers); the tasks are in the plan.

## Dev image (step 2, merged)
1. **pi-dev's budget** is the same as pi-web's: $5 and 200M tokens a day. Real dev tasks may need more.
   Assumed: keep it, and watch `agentctl ps` during the first task.
2. **Where pi runs vs where the repo is.** pi loads `CLAUDE.md` only from its working directory and the
   directories above it. `agentctl run` starts pi in `/workspace`, so a repo cloned into
   `/workspace/<repo>` doesn't get its CLAUDE.md loaded. Options: `run` takes a working directory (a
   validated repo name), or the orchestrator's task prompt says to read it. Assumed: decide with the
   orchestrator (step 6).

## Git bundles (step 1, merged)
3. **Pruning quarantine refs:** `refs/agents/<agent>/*` aren't pruned when the agent deletes a branch;
   each fetch overwrites them and you delete them yourself. Assumed: keep it that way.
4. **Size cap:** `bin/agent-fetch` refuses bundles over 512 MiB (`AGENT_FETCH_MAX_MB`). Assumed: fine.
5. **Tags on re-send:** `bundle-in` into an existing clone updates only the operator's branches, not tags.
   Assumed: fine.

## Tracker (step 5, merged)
6. **bd sends anonymous usage metrics by default** (to gastownhall-eventsapi.com, keyed by a machine ID).
   The scripts now set `DO_NOT_TRACK=1` and `bd metrics off`, but the subagent's first scratch `bd init`
   on this host, before that was in place, appears to have sent one event (no issue data). FYI.
7. **Off-host backup of the tracker:** a Dolt remote on the GitHub repo (`refs/dolt/data`, readable by
   anyone who can read the repo), a JSONL export committed to the repo, or the host backups of Phase 6.
   Assumed: local only (`orchestration/bin/tasks backup sync`) for now.
8. **What the orchestrator may take:** only issues you label `agent`. Assumed: yes, opt-in.

## kill-all (step 4, merged)
9. **After `resume`, agents stay stopped;** you bring each back with `agentctl recreate <agent>`.
   Alternative: resume restarts the agents it stopped. Assumed: stay stopped.
10. **SIGKILL at once, no grace period:** an agent's last state writes can be lost. Assumed: fine for an
    emergency stop.
11. **The gateway's admin (15000, localhost) and readiness (15021) ports** stay up under the deny-all
    config (and the gateway itself is stopped anyway). Assumed: fine.

## Review F1–F3 (step 4, merged)
12. **Several Telegram agents on one bot:** two agents polling one bot steal each other's updates, so the
    gateway now refuses a second Telegram agent (commit aadd5d6, revertible). Long term: one bot per
    agent (a BotFather bot and a secret each, a route per agent), or keep one Telegram agent?
    Assumed: one Telegram agent.
13. **Stopping or restarting the firewall unit now stops or restarts every agent and the gateway**
    (fail closed). Re-apply rules with `systemctl reload agentplane-firewall` instead. FYI.

## Tests (step 3, branch `tests`, being updated for the merged code)
14. **Archived Phase 0 scripts** (`docs/phase0/`) fail shellcheck (SC2164) and are excluded from the
    suite. Assumed: keep them excluded, since they're a record and not run.
15. **`install.sh` copies `tests/` to `/opt/agentplane`**, stubs included (inert: they refuse to run
    without their state dir and aren't on any PATH). Assumed: leave it; excluding is a one-line change.
16. **`bin/claude-token` may store a truncated token** if `claude setup-token` wraps the token across
    lines. Whether it does is unverified: run `bin/claude-token` in an 80-column terminal and compare the
    stored token's length with what was printed. Assumed: fix after that check (an expected-failure test
    marks it).
17. **Helper containers** (one-shot chown/wipe, config validation) have no memory or pids limits. They
    have the base hardening and `--network none`, and the invariant covers agent containers only.
    Assumed: add limits anyway when convenient.

## Orchestrator (step 6, merged)
18. **Review state:** `in_progress` + label `awaiting-review`, assigned to you (no custom bd status).
19. **Failure policy:** reopen with label `failed`, so a failing task isn't retried in a loop; you remove
    the label to retry.
20. **Results go in comments, not notes:** notes become part of the next agent's prompt, so one run's
    untrusted output would feed the next agent. (Departs from ADR 0025's `--append-notes`.)
21. **No commits** still goes to review, not failed.
22. **A failed destroy after successful work** exits 0 with a loud warning.
