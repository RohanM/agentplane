# 0028: The boundary between agentplane and orchestration, and its contract

Date: 2026-12-14 · Status: accepted. **Amended by 0037:** `orchestration/` is removed; the boundary holds for skills. Step 6a of the
[self-hosting MVP](../plans/self-hosting-mvp.md). **Amends 0025 and 0026** (paths; how orchestrate asks
the stack).

## Context
The operator drew this line during the quiz (A2; the answers are in git history:
`git show e0da3a3:docs/plans/next-session.md`): agentplane
runs sandboxed agents; something else decides what they work on. Step 7 (a reviewer, merging, notifying)
will grow that something else, so the line should exist before it does.

What `bin/orchestrate` (ADR 0026) leaned on that wasn't agentctl's interface:
- it parsed the text of `agentctl status` (output for people: a banner regex for the kill switch, and a
  regex over unit and container lines to find an existing agent);
- it copied agentctl's name regex, and read `profiles/<name>.yaml` in the operator's clone, which is not
  what is installed in `/opt/agentplane`;
- the repo name (`agentplane`), the prompt and the checks to run were fixed in the script.

## Decision
**Two sides, one repo for now.**

| | agentplane | orchestration (`orchestration/`) |
|---|---|---|
| Does | runs sandboxed agents | decides what they work on |
| Has | `bin/agentctl`, `lib/agentctl/`, `bin/render.py`, gateway, resolver, images, profiles, host units, `install.sh`, `bin/agent-fetch`, `bin/claude-token`, the kill switch | `bin/orchestrate`, `bin/tasks`, `bin/tasks-setup`, `lib/common.sh`, `project.json`, `prompt.md`, `tests/`; later the review states and pipelines (step 7) |
| Runs as | `agentplane` (agentctl), installed to `/opt/agentplane` | the operator, from their clone; never installed (`install.sh` excludes it) |
| Knows | agents, profiles, names, bundles | issues, tasks, the tracker, projects, prompts |

agentplane knows nothing of issues, tasks or trackers: to agentctl, `t-ap-12` is a name like any other.

**The contract.** Orchestration reaches agentplane only through:
1. `sudo -u agentplane agentctl` with its documented subcommands and flags. Used today: `status --json`,
   `status` (only to refresh sudo's timestamp; the output is discarded), `spawn`, `bundle-in`, `run --in`,
   `destroy [--keep-workspace]`. ADR 0029's `notify` joins them when it lands.
2. `bin/agent-fetch` (ADR 0020), which itself uses `agentctl bundle-out`.

It doesn't read `/opt/agentplane`, `/var/lib/agentplane`, `profiles/` or `lib/agentctl/`, and doesn't parse
output meant for people (`status`, `ps`). Where it needs to know something about the stack, agentctl
answers. agentctl keeps its invariant: fixed subcommands and validated names; `--json` is a fixed flag.

**`agentctl status --json`**, schema 1: one JSON object.

| Field | |
|---|---|
| `schema` | `1` |
| `killed`, `killed_since` | the kill switch (ADR 0023): `true` and its time, or `false` and `null` |
| `name_pattern` | the regex agentctl checks names with (agents, repos in `bundle-in`/`run --in`) |
| `profiles` | the installed profiles' names, sorted |
| `services` | `gateway`, `resolver`: `{"unit": <systemctl is-active>}` |
| `agents` | one object per agent kill-all would find (agent directories, agent containers, agent units), so a half-made one counts: `name`, `kind` (`pi`/`zeroclaw`), `profile` (or `null`), `complete` (it has a gateway token), `unit`, `container`, `state` (`running`/`stopped`/`absent`), `owner` (the agent that spawned it, or `operator`; ADR 0032), `grants` (its profile's, or `null`). With `--as <agent>`, only that agent, what it owns and what its control grants name |

Fields may be added without a new schema number. Renaming or removing one, or changing what it means,
needs `schema: 2`; orchestrate refuses any schema but 1. The command is read-only and fails if docker can't
be asked, so an empty `agents` is never a guess. Memory and CPU stay in the text forms (`docker stats` is
slow and for people). render.py builds the JSON (`status-json`), skipping names that don't match.

**The project config**, `orchestration/project.json` (`ORCHESTRATE_CONFIG` points elsewhere), read with jq,
never sourced:

| Key | Today | Used for |
|---|---|---|
| `repo` | `agentplane` | `/workspace/<repo>` in the agent; the name for `bundle-in`, `run --in`, `agent-fetch`. Checked against `name_pattern` |
| `base` | `main` | default for `--base` |
| `profile` | `pi-dev` | default for `--profile`; checked against `profiles` |
| `prompt` | `prompt.md` | the prompt template, relative to the config |
| `checks` | `tests/run.sh if it exists, otherwise the checks in docs/sandbox-dev.md` | the checks the agent is told to run (and, in step 7, the reviewer) |

The template holds the fixed instructions. Placeholders: `{{ID}}`, `{{REPO}}`, `{{BASE}}`, `{{BASE_SHA}}`,
`{{BRANCH}}` (`task/<id>`, which orchestrate fetches), `{{CHECKS}}`; any other `{{…}}` is refused. The
values are checked (id, branch, sha) or the operator's own (checks). orchestrate still appends the issue
between its markers, as data (ADR 0026's trust table is unchanged). The default config gives the same
prompt as before. The repo sent to the agent is still the clone orchestrate runs from.

**Same repo, for now.** What the two sides share: `versions.env` (the bd pins, by the repo's invariant),
`tests/run.sh`, `tests/runner.py` (it runs `orchestration/tests/` too), `tests/support.py` and the sudo stub,
and `CLAUDE.md`. A separate repo when a second project or a second orchestrator needs one.

## Consequences
- Files moved with `git mv` (history follows with `git log --follow`):
  `bin/{orchestrate,tasks,tasks-setup}` → `orchestration/bin/`, `lib/tasks/common.sh` →
  `orchestration/lib/common.sh`, `lib/tasks/seed.json` → `orchestration/seed.json`,
  `tests/test_{orchestrate,tasks_setup}.py` and `tests/stubs/agentctl-fake` → `orchestration/tests/`.
  Commands are now `orchestration/bin/orchestrate`, `orchestration/bin/tasks`,
  `orchestration/bin/tasks-setup`. The tracker's data and the runs directory don't move.
- A profile is checked against what is installed, not the clone: one added in the clone but not yet
  installed is refused before the claim (before, spawn failed after it).
- `--dry-run` still doesn't call sudo, so it can't check the kill switch, the profile or the names; it says
  so, and the real run checks them before claiming.
- The fake agentctl in orchestration's tests answers `status --json` with the same fields;
  `test_agentctl.Status` checks the real one, including that `name_pattern` is agentctl's own regex.
- When orchestration moves to its own repo: the bd pins go to its own versions file; it needs its own
  test harness (or a copy of `support.py` and the sudo stub); and it needs `agent-fetch` from somewhere
  other than its own clone (open question below).
- Branches in flight (`review-merge`, `followups`) touch `bin/orchestrate` and `install.sh`: git's rename
  detection carries their changes to `orchestration/bin/orchestrate`; new user-facing `bin/tasks` text in
  them needs the same `orchestration/` prefix.

## Open questions
- Several projects: one config per project and `--project NAME` (with the source clone as a setting), or
  one orchestration checkout per project? Today there is one, and the clone is orchestrate's own.
- After the split, where does orchestration get `agent-fetch`: installed by `install.sh` to
  `/usr/local/bin` (it runs as the operator, not agentplane), or vendored?

## Not yet run on the host
TODO, after merging (verifies the real agentctl, docker and systemd):
- `sudo -u agentplane agentctl status --json | jq .` lists the gateway and resolver units, every agent
  with the right `state`, and the installed profiles; with the kill switch set, `killed: true`.
- `orchestration/bin/orchestrate --dry-run` prints the same prompt as before, and a real run (ADR 0026's
  checklist) works from the new paths.
- `sudo ./install.sh --check` doesn't copy `orchestration/` to `/opt/agentplane`, and an `rsync --delete`
  removes the old `/opt/agentplane/bin/{orchestrate,tasks,tasks-setup}` and `lib/tasks/`.
