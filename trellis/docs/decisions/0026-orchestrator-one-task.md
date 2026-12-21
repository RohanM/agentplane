# 0026: An orchestrator for one task (`orchestration/bin/orchestrate`), and `agentctl run --in <repo>`

Date: 2026-12-14 · Status: superseded by 0037 (`orchestration/` is removed; ADR 0032's `orchestrate` skill replaces it).
Step 6 of the [self-hosting MVP](../plans/self-hosting-mvp.md). **Amended by 0028:** it moved to `orchestration/`, and asks agentctl for status. **Amended by 0030:** after a successful run, an
Opus reviewer agent reviews and fixes the work, and approved work with passing checks is merged into `main`
(fast-forward, no push) and the issue closed; anything else waits for the operator as below. The operator
is notified by Telegram (`agentctl notify`, ADR 0029). `--no-review` keeps the flow described here.

## Context
The pieces exist: the tracker on the host (ADR 0025), git in and out of agents as bundles (ADR 0020), a pi
profile that can run agentplane's checks (ADR 0021), and the test suite (ADR 0022). Joining them by hand is
a dozen commands per task. The plan's goal is that a task goes from the tracker through an agent and comes
back as commits for review, with the operator merging and deploying.

pi loads `CLAUDE.md` only from its working directory and the directories above it (ADR 0021), and
`agentctl run` started pi in `/workspace`, one level above a repo sent with `bundle-in`.

## Decision
**`orchestration/bin/orchestrate`**, run by the operator as themself, from their own clone, like `bin/agent-fetch`. It
reaches the stack only through `sudo -u agentplane agentctl`, and the tracker only through `orchestration/bin/tasks` with
`BEADS_ACTOR=orchestrator`. No new privileges, and no new agentctl command.

### The flow
1. **Pick.** With `--issue <id>`: that issue, which must be open, labelled `agent`, and not labelled
   `operator`, `failed` or `awaiting-review`, and not an epic; it's claimed with `bd update --claim`.
   Otherwise `orchestration/bin/tasks ready --claim --label agent --exclude-type epic --exclude-label
   failed,operator,awaiting-review --json` (ADR 0025, plus the exclusions). Nothing ready: exit 3.
   Before claiming, `agentctl status` must answer and show no kill switch (ADR 0023).
2. **Spawn** `t-<id>` (lowercased; any character outside `[a-z0-9-]` becomes `-`; checked against agentctl's
   name regex) with `--profile` (default `pi-dev`, ADR 0021; e.g. `pi-claude`). An agent of that name that
   already exists (a kept one) is never touched: the run stops.
3. **Send the repo in:** `git bundle create <run dir>/in.bundle refs/heads/<base>` (default `main`), then
   `agentctl bundle-in t-<id> agentplane` on stdin. The base commit is read from the bundle, so later
   counts use what the agent actually got.
4. **Run:** the prompt is fixed instructions (work in `/workspace/agentplane`; read its `CLAUDE.md` and
   `docs/sandbox-dev.md` first; branch `task/<id>`; never push; run `tests/run.sh`, else the
   `docs/sandbox-dev.md` checks; end with a summary of at most 40 lines) and then the issue's title,
   description, design, acceptance criteria and notes between `===== BEGIN/END ISSUE` markers.
   `timeout -k 30s <--timeout, default 60m> sudo -n -u agentplane agentctl run t-<id> --in agentplane`,
   prompt on stdin; stdout to `run.log`, stderr to `run.err`.
5. **Fetch** with `bin/agent-fetch t-<id> agentplane <base commit>`: every branch lands in
   `refs/agents/t-<id>/*` after agent-fetch's checks (ADR 0020).
6. **Record** (below), then `orchestration/bin/tasks backup sync` (ADR 0025 asks for it after each task; best effort).
7. **Clean up:** `agentctl destroy t-<id>` (`--keep-workspace` with the flag of that name), or nothing with
   `--keep-agent`. Done in an EXIT trap, so it happens on failure and on Ctrl-C/SIGTERM too.

Each run has a directory, `~/.local/share/agentplane/runs/<id>-<UTC time>/` (`AGENTPLANE_RUNS_HOME`),
mode 0700: `issue.json`, `prompt.md`, `run.log`, `run.err`, `orchestrate.log`, `result.txt`, `comment.txt`,
`status` (`ok`/`failed`). Runs are never deleted by the script.

`--dry-run` prints the issue, the agent name, profile, base, timeout and the full prompt, and claims,
spawns and writes nothing (it doesn't call sudo; without `--issue` it shows what `bd ready` lists first).

### `agentctl run <agent> [--json] [--in <repo>]`
`--in` takes a name checked with the agent name regex and starts pi in `/workspace/<repo>` (`docker exec
-w`), after checking that the directory exists in the container (`docker exec <c> test -d`). Chosen over
relying on the prompt: it's a few lines, nothing free-form reaches docker, and pi (and Claude Code
through pi-claude-bridge) then loads the repo's `CLAUDE.md` on its own. The prompt still says to read it.

### State on the issue
| When | Status | Assignee | Labels | Other |
|---|---|---|---|---|
| claimed | `in_progress` | `orchestrator` | `agent` | bd's claim (with a lease, below) |
| done | `in_progress` | the operator (`id -un`) | + `awaiting-review` | a comment; metadata `agent`, `run_dir`, `bundle_ref` (`refs/agents/t-<id>/task/<id>`), `base` |
| failed | `open` | none (`unclaim --if-assignee orchestrator`) | + `failed` | a comment; metadata `run_dir` |
| you merged | `closed` | | | `orchestration/bin/tasks close <id> --reason …` (yours) |

- **Done** means "awaiting your review", whatever the agent did: no commits on `task/<id>` is said in the
  comment, not treated as a failure (the summary may be the answer). Assigned to you, so `orchestration/bin/tasks list
  --assignee <you>` is the review queue. There is no custom status: bd's `in_progress` plus the label.
- **Failed** is chosen over "unclaim only": an issue that fails the same way every time would otherwise be
  taken again by the next run. `failed` keeps it out of `ready --label agent` until you remove the label
  (`orchestration/bin/tasks label remove <id> failed`); the comment says that. One exception: when the agent name is
  already taken (a kept agent), the issue is only unclaimed, since the task itself didn't fail.
- Results go in a **comment**, from a file (`bd comments add -f`), not in `--append-notes`: the agent's
  text never reaches a command line, and notes are part of the next prompt while comments aren't, so one
  run's (untrusted) output isn't fed to the next agent as if it were the operator's notes.

### Failure handling
Any failing step (`set -e`), a `die`, a nonzero `agentctl run` (exit 124: timeout), or INT/TERM/HUP ends in
the EXIT trap. It stops the run if it's still going (TERM to `timeout`, which passes it on), destroys the
agent unless `--keep-agent` (also after a part-way spawn: `destroy` handles half-made agents), writes the
comment with the step that failed and the reason, labels and unclaims the issue, and keeps the run
directory. A failed destroy is reported in the comment and on the terminal with the command to finish it.
The run step runs in the background and the script `wait`s, so a signal is handled at once rather than
after a 60-minute run. Exit codes: 0 done, 1 failed, 2 usage, 3 nothing ready.

### Concurrency
One orchestrator at a time: `flock -n` on `<runs>/.lock`, held for the whole run; a second one exits 1
before touching the tracker. Later, for N tasks in parallel: the claim is already atomic in bd and agent
names are per issue, so the lock becomes a counting semaphore (N lock files, `flock -n` on the first free
one) or a supervisor that starts N workers; per-run directories don't collide. What needs care then:
memory (N × the profile's limit; check `agentctl ps`), the OpenCode Go allowance and per-agent budgets
(ADR 0015), bd's single-writer lock (short calls wait for each other, ADR 0025), and claim leases (below).

### Trust
| Input | Trusted? | Handling |
|---|---|---|
| Issue text | No (agents may write issues later) | only into the prompt file, on stdin; never on a command line; printed with control characters stripped; the id is checked against `^[A-Za-z0-9][A-Za-z0-9._-]{0,62}$` before it's used in names, refs or bd arguments |
| The agent's output (summary) | No (ADR 0011: it may be prompt-injected) | saved as is in `run.log`; on the issue and terminal at most 4000 bytes, control characters stripped; never run, parsed or put in argv |
| The agent's commits | No | only via `bin/agent-fetch` (ADR 0020) into `refs/agents/t-<id>/*`; commit subjects stripped of control characters; **you review** with `git log -p <base>..refs/agents/t-<id>/task/<id>` before merging or running anything in them |
| bd's JSON | Yes (your tracker), but checked | ids validated, status/assignee checked after the claim |
| The prompt's instructions | Ours | fixed text; the issue can't change them, though it can try (the agent is sandboxed either way) |

## Consequences
- One command per task: `orchestration/bin/orchestrate`, then review, merge, `orchestration/bin/tasks close`. Deploying stays yours.
- The `pi-dev` agent has `web` egress; the issue text reaches the model as its prompt.
- **Leases:** bd's claim sets a 5-minute lease (`lease_expires_at`). Only `bd reclaim` acts on expired
  leases, and nothing runs it, so a long run keeps its claim. Moving the done issue to you clears the
  lease. If a reclaim reaper is added later, the orchestrator must `bd heartbeat` during the run.
- On timeout or Ctrl-C, `docker exec` may leave pi running in the container (ADR 0012's open item);
  `destroy` ends it. With `--keep-agent` it may go on until you destroy the agent.
- `--keep-workspace` leaves `/var/lib/agentplane/agents/t-<id>/workspace`; a later spawn of the same name
  reuses it, and `bundle-in` then only updates `refs/remotes/operator/*` (ADR 0020).
- The run's sudo calls must not prompt mid-run: `agentctl status` is called (in the foreground) before
  the claim and again before the run, so any password prompt happens there; the run itself uses `sudo -n`.
- Tests (`orchestration/tests/test_orchestrate.py`): a fake agentctl behind the sudo stub (`orchestration/tests/agentctl-fake`,
  real git) and the real pinned bd in a scratch tracker (`tests/run.sh` fetches bd into `tmp/test-cache/`
  like agentgateway; skipped without it). They cover the loop, the prompt, the issue states, dry-run,
  refusals, timeout, SIGTERM, failed spawn/run/destroy, keep flags, the kill switch, an existing agent and
  the lock. They add about 45 s to the suite's wall time (bd takes ~1 s per call).

## Not yet run on the host
`TODO`, after merging (verifies sudo, the real agentctl and pi, under gVisor):
- `orchestration/bin/orchestrate --dry-run` lists the expected issue and prompt.
- A small task labelled `agent` (below): the run ends with "awaiting your review"; `orchestration/bin/tasks show <id>`
  shows the comment, `awaiting-review`, you as assignee and the metadata; `git log
  main..refs/agents/t-<id>/task/<id>` shows the agent's commits; `agentctl status` shows no `t-<id>`.
- `agentctl run --in agentplane` starts pi in the repo, and pi loaded `CLAUDE.md` (ask it in the task to
  quote the first invariant; check `run.log`).
- `--timeout 2m` on a task that takes longer: exit 1, the issue `open` + `failed`, no `t-<id>` left in
  `agentctl status`, and no pi process left (`docker ps` as root shows no `pi-t-<id>`).
- Ctrl-C during the run: the same as the timeout, within a few seconds.
- With a password-protected sudo: the prompt comes before the claim, not during the run (or use NOPASSWD
  for `-u agentplane agentctl`).
- `pi-dev`'s 2 GiB and the $5/day budget hold a real task with `tests/run.sh` (watch `agentctl ps`).

## Amended by 0028
orchestrate moved to `orchestration/bin/orchestrate` (with `tasks`, `tasks-setup`, the seed and the tests).
It asks the stack through `agentctl status --json` (kill switch, installed profiles, existing agents, the
name rule) instead of parsing `status` and reading `profiles/`, and takes the repo name, default profile
and base, prompt and checks from `orchestration/project.json` and `orchestration/prompt.md`.
