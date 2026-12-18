# Next session: quiz the operator, then plan

Written 2026-12-14 at the end of a long build session, for the next Claude session. Everything below is
on `main` (74b612a and later). No branches or worktrees are open.

## Your job
1. Read `CLAUDE.md`, `README.md`, `docs/plans/self-hosting-mvp.md` (the plan and its status), and this
   file. Read an ADR only when a question below points to it.
2. **Quiz the operator, one question at a time**, in the order below. For each question:
   - Give 2–4 sentences of context, the options, and the recommendation.
   - Wait for the answer. Don't batch questions.
   - Record the answer straight away under "Answers" at the end of this file: the question number, the
     decision, and any nuance.
   If the operator says "default" or "fine", take the recommendation.
3. After the quiz, **write the next-steps plan.** Update `docs/plans/self-hosting-mvp.md` from the
   answers. For each decision, add a task under the right step, or a follow-up section, naming the files
   it touches (the "If…" lines below say which). Then propose an order of work to the operator, and
   ask before building anything.
4. Commit as you go: `docs/plans/*` only, unless the operator asks for more. End each commit message
   with the line `Co-Authored-By: <your model> <noreply@anthropic.com>`. Push when the operator agrees.

Ground rules:
- The operator runs every privileged step. You may run only `sudo -n -u agentplane agentctl
  status|ps|logs <x>|diag <agent>` yourself (read-only).
- Nothing built in the last two days has run on the host yet. Deploying it is the operator's job (part
  B, below).
- `docs/plans/open-questions.md` is the raw log, numbered 1–22. This file is the curated, ordered version
  and adds the F4–F15 questions. Don't ask a question twice.

## Part A: the quiz (in this order)

### A1. Telegram with more than one agent (open-questions 12; ADR 0024)
Each agent that polls the same bot takes the updates the others would have got, so two agents on one
bot steal each other's messages. The gateway now refuses a second Telegram agent (commit `aadd5d6`).
- **(a) One Telegram agent for good.** `assistant` is the chat front door, and other agents are reached
  through agentctl or the orchestrator.
- **(b) One BotFather bot per Telegram agent**, with a secret and a gateway route per agent.

Recommend (a) for now. If (b): new ADR; `bin/render.py` (cmd_gateway Telegram keys, the one-agent check),
`gateway/config.template.yaml` (`:4100` routes), the secrets layout, `site.example/secrets.README`.

### A2. Orchestrator issue states (open-questions 18, 19, 21, 22; ADR 0026)
Current behaviour of `orchestration/bin/orchestrate`:
- **Success:** the issue stays `in_progress`, gets the label `awaiting-review`, and is assigned to the
  operator. The operator closes it after merging.
- **Failure:** reopened with the label `failed`, so it isn't retried in a loop. The operator removes the
  label to retry.
- **No commits:** still goes to review, not marked failed.
- **A failed `destroy` after good work:** exits 0, with a loud warning.

Ask whether to keep all four, or change any. Recommend keeping them. Changes go in `orchestration/bin/orchestrate`,
`orchestration/tests/test_orchestrate.py` and ADR 0026.

### A3. Where run results are written (open-questions 20; ADR 0025 vs 0026)
The orchestrator writes the agent's summary as a bd **comment**, not into the issue's **notes**. Notes
become part of the next agent's prompt, so one run's untrusted output would feed the next agent.
Recommend comments; then ADR 0025's mention of `--append-notes` should be amended to match.

### A4. Off-host backup of the tracker (open-questions 7; ADR 0025)
The tracker lives in `~/.local/share/agentplane/tasks`, backed up only locally (`orchestration/bin/tasks backup
sync`). Options:
- a Dolt remote on the GitHub repo (`refs/dolt/data`; readable by anyone who can read the repo, including
  future agents with GitHub access);
- a JSONL export committed to the repo;
- leave it to the host backups of Phase 6.

Recommend: a JSONL export committed under `docs/tasks/` until Phase 6 backups exist, but only if the
repo stays private; otherwise local only. Ask whether the repo is public.

### A5. Telegram token storage (F10; ADR 0027 question 1)
The bot token is passed to the gateway with `docker create -e NAME`. That keeps it out of `ps`, but it
sits in the container's config, readable by `docker inspect` (root and the docker group, i.e.
`agentplane`, which can read the secret file anyway). The alternative is to have the gateway read it
from a mounted file. That needs a test with the pinned agentgateway: can a path rewrite read a file?
Recommend: leave it, low value. If changed: `lib/agentctl/gateway.sh` (`gw_docker`), the gateway
template, ADR 0007/0008.

### A6. Agent output on the operator's terminal (F14; ADR 0027 question 2)
`agentctl run` passes the agent's output straight to the terminal, so escape sequences can rewrite the
screen, set the clipboard (OSC 52) or change the title. Proposed:
- `run` filters ESC and the other C0/C1 control characters except newline and tab, but only when stdout
  is a terminal. Raw output is kept when redirected, and `--json` is unchanged.
- `attach` can't be filtered, since tmux in the container is the agent's. Document that, and recommend a
  terminal that ignores OSC 52 and title changes.

Recommend: yes, build it. Files: `lib/agentctl/workspace.sh` (`cmd_run`), tests, docs. Ask which terminal
the operator uses (for the `attach` note).

### A7. Restart behaviour after `kill-all` (open-questions 9, 10; ADR 0023)
- After `resume`, agents stay stopped, and the operator brings each back with `agentctl recreate`.
  Alternative: `resume` restarts the agents it stopped.
- kill-all sends SIGKILL at once, with no grace period, so an agent's last state writes can be lost.

Recommend keeping both: it's an emergency stop.

### A8. pi-dev budget (open-questions 1; ADR 0021)
`pi-dev` has the same cap as pi-web: $5 and 200M tokens a day. Recommend: keep it, and check `agentctl
ps` after the first orchestrated task. If raised: `profiles/pi-dev.yaml`, then `agentctl reload`.

### A9. Supply-chain pinning depth (F5; ADR 0027 question 4)
Base images are now pinned by digest, and gVisor by version and key. The Debian packages installed in
the images (`apt-get install`) aren't pinned; they come from whatever bookworm serves at build time.
Pinning them means `snapshot.debian.org`. Recommend: not yet (a lot of churn); revisit with Phase 6
updates.

### A10. Quick confirmations (ask together, as one yes/no list)
Each has a default in place. Confirm all of them, or name the ones to change:
- bundles: quarantine refs aren't pruned automatically (open-questions 3)
- bundles: 512 MiB fetch cap (4)
- bundles: tags aren't updated on re-send (5)
- the orchestrator takes only issues labelled `agent` (8)
- the gateway's admin and readiness ports stay up under deny-all (11)
- archived `docs/phase0/` scripts are excluded from shellcheck (14)
- `install.sh` copies `tests/` to `/opt/agentplane` (15)
- F9: run the strace check on the host before restructuring the state mounts (ADR 0027 question 3)

### A11. FYIs (tell the operator; no answer needed)
- **bd metrics:** bd sends anonymous usage metrics by default. Our scripts turn them off, but one event
  was probably sent from a scratch `bd init` before that (open-questions 6).
- **Firewall unit:** stopping or restarting it now stops or restarts every agent (fail closed). Re-apply
  rules with `systemctl reload agentplane-firewall` (open-questions 13).
- **Claude token:** `bin/claude-token` may store a truncated token if `claude setup-token` wraps it
  across lines (open-questions 16). Check on the first real use: compare the stored token's length with
  what was printed.
- **Helper containers:** the one-shot chown, wipe and validation containers have no memory or pids
  limits. The invariant covers only agent containers (open-questions 17).
- **A side effect on this host:** a `gpg --show-keys` run created an empty `~/.gnupg` for rohan.

## Part B: deploying to the host (the operator runs these; offer this as the first next step)
Nothing since ADR 0016 has run on the host. In order, stopping at the first failure:
1. `git pull`, then `tests/run.sh`. If `test_agentctl.KillAll` fails, rerun it: it's a known flaky test
   under load.
2. `sudo ./install.sh --check`, then `sudo ./install.sh`.
   - It moves runsc from 20261207.1 to 20261207.4 and holds it.
   - It installs python3-yaml.
   - It applies the new atomic firewall script and records its rules.
   - It installs the units that require the firewall, then runs daemon-reload.
   - A second `--check` should change nothing.
3. `sudo -u agentplane agentctl up`: rebuilds the gateway and resolver images. The gateway is swapped
   while agents keep running (ADR 0027, F6).
4. `sudo -u agentplane agentctl recreate assistant`: new ZeroClaw image, Telegram key (ADR 0024), full
   autonomy (ADR 0011). Then send it a Telegram message.
5. `sudo -u agentplane agentctl recreate pi`, and `recreate reviewer` or `destroy reviewer`.
6. Claude: run `bin/claude-token`, then `spawn pi-claude claude1`, then `echo 'Reply with OK.' | sudo -u
   agentplane agentctl run claude1` (ADR 0017).
7. Tracker: `orchestration/bin/tasks-setup --seed`, then `orchestration/bin/tasks ready --exclude-type epic` (ADR 0025).
8. A first orchestrated task: the commands are in ADR 0026 ("For the human to try a first real task").
9. Optional checks, each in its own ADR's "Not yet run on the host" list:
   - kill-all and resume (0023)
   - firewall fail-closed (0024)
   - git bundles (0020)
   - `tests/run.sh` inside a pi-dev agent (0021)

## Part C: work after the quiz (to plan, not to start without asking)
- **Fix the flaky test** `test_agentctl.KillAll.test_kill_all_and_resume`: it fails about 1 run in 3
  under parallel load, probably a timeout in the stubbed kill path.
- **Plan step 7, the two-stage pipeline:** implementer, then a reviewer agent on the fetched branch, then
  the operator. It builds on `orchestration/bin/orchestrate`.
- **Host smoke tests,** `tests/smoke.sh`: the checks that need root, docker or gVisor, from the ADRs'
  host lists.
- **Follow-ups from the answers above.**
- **Later, unchanged:** workflows, possibly outside agentplane (e.g. Open Factory Spec); `beads-mcp`
  through the gateway; GitHub PRs; the Phase 6 operations items.

## Answers
(Record them here as the quiz goes.)

- **A1:** (a). One Telegram agent for good: `assistant` is the chat front door; other agents are reached
  through agentctl or the orchestrator. No code change (the one-agent check stays).
- **Boundary (raised by the operator during A2):** draw a line between agentplane (runs sandboxed agents:
  agentctl, gateway, profiles, bundles, kill switch) and orchestration (tracker, orchestrate, review
  states, pipelines). Same repo for now. Orchestration uses only `agentctl` and `agent-fetch`; agentplane
  knows nothing about issues or tasks. To plan: a short ADR; move the orchestration files into their own
  directory; before step 7, machine-readable agentctl status, and the project-specific prompt and repo
  name in config; a separate repo once a second project or orchestrator needs it.
- **A2:** changed for success only. A sandboxed Opus agent reviews the branch, fixes what it finds, and the
  work is merged **straight into `main`** (no integration branch). The operator is notified but never
  blocked on. Failure, no commits, and a failed destroy stay as they are. This pulls step 7 forward.
  Risk raised and accepted "for now, we'll tighten this as we go": Opus is the only gate before agent
  code runs on the host (`tests/run.sh` as rohan, `install.sh` as root). Assumed until said otherwise: if
  the reviewer rejects the work or tests fail, it isn't merged and goes to the operator.
- **A2b (notification):** (a). A Telegram message through a new, generic `agentctl notify` (text sent via
  the gateway, so the token stays there). Only issue id, outcome and commit range; no agent-written text.
- **A3:** (a), results stay in comments; amend ADR 0025. Addition: the Opus reviewer may add to the issue's
  notes when there will be a next run and it should know something (notes go into its prompt). Plan: the
  reviewer returns a delimited, size-limited note and the orchestrator appends it, never through argv
  (TODO: check `bd` can take notes from a file). The implementer's own output never goes into notes.
- **A4:** (c). Local only until the Phase 6 host backups exist. The repo will be public in future, so
  tracker data doesn't go into it (no Dolt remote on GitHub, no committed JSONL export).
- **A5:** (a). Leave the Telegram token as a container env var.
- **A6:** (b). Leave `agentctl run` output unfiltered (F14 accepted; record it in ADR 0027).
- **A7:** (a), for now. Agents stay stopped after `resume`; SIGKILL with no grace period.
- **A8:** (a). Keep pi-dev's $5 / 200M tokens a day; check `agentctl ps` after the first orchestrated task.
- **A9:** (a). Don't pin Debian packages yet; revisit with the Phase 6 update process.
- **A10:** all confirmed "for now", except 15: `install.sh` shouldn't copy `tests/` to `/opt/agentplane`
  (it rsyncs the whole repo; exclude `/tests`).
- **A11:** FYIs passed on with the plan.
