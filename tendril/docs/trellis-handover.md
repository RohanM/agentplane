# Handover: Trellis changes for Tendril

From the Tendril design session, 2026-12-20. For the agent working on Trellis. The operator accepted these changes on 2026-12-20.

## Goal

Tendril is an agent orchestrator built on Trellis, in its own repo. A **gardener** is a Trellis agent that holds a long-running goal. Tendril wakes it on events, and it splits the goal into tasks. A **sprout** is a Trellis agent that does one task and is then destroyed. Tendril is a Rust host service with SQLite and a web UI. It decides what agents work on, and Trellis keeps running them and enforcing grants. This keeps the boundary from ADR 0028 and ADR 0032. Tendril's design is `docs/design.md` in the Tendril repo. Copy anything you need from it into the ADRs, because the Trellis agent may not be able to read that repo.

Trellis needs five changes. Each one below has what to build, why Tendril needs it, and a check. Record each decision as an ADR, as `CLAUDE.md` asks. None of these changes alters an invariant in `CLAUDE.md`.

Tendril's phases need them in this order:

| Tendril phase | Needs |
|---|---|
| 3. Agents reach Tendril | changes 1 and 2 |
| 4. Tendril runs sprouts | changes 3 and 4 |
| 5. Gardeners | change 5 |

## 1. Tendril as a second MCP target on the gateway

Agents call Tendril's tools to create tasks, post comments, and update a goal's journal. The operator wants these tools to be part of Trellis's MCP server, not a new route.

Build:

- In `gateway/config.template.yaml`, add a target `tendril` to the `:3000` MCP listener, next to `broker`. Use the same transformation, so the gateway sets `x-trellis-agent` from `apiKey.user` and replaces any value the client sent.
- In `@MCP_RULES@`, add the allow rule `mcp.tool.target == "tendril"`, written the same way as the broker's rule.
- Tendril listens on the host's `tr-mcp` address on its own port. Propose 3101, beside the broker's 3100. Open that port to the `tr-mcp` bridge alone in the firewall, as for the broker.
- Make the target optional with a site key, for example `TENDRIL_URL`. When the key is unset, render no target and no rule, so a host without Tendril is unchanged.

Check:

- With the target configured, `tools/list` from an agent shows both the broker's tools and Tendril's tools.
- A call to a Tendril tool reaches Tendril with `x-trellis-agent` set to the caller. A forged `x-trellis-agent` from the client is replaced.
- With `TENDRIL_URL` unset, the rendered config matches what it is today.

`TODO`: the template notes that `mcp.tool.name` rules are untested with more than one target, because the gateway may prefix tool names. Check that the broker's rule and its tools still work with two targets, and record the tool names agents see.

## 2. A Tendril user that can act as an agent

Tendril starts and controls agents through `trellis --as <agent>`, so Trellis checks that agent's grants, ownership, and the no-escalation rule. Tendril never repeats a grant check, so Trellis stays the one place where policy is enforced.

Build:

- A sudoers rule for the Tendril system user, modelled on the `trellis-broker` rule in `host/sudoers.d/trellis`. It allows `/usr/local/sbin/trellis ^--as <name> (...)$` for `spawn`, `run`, `status --json`, `destroy`, `bundle-in`, and `bundle-out`, plus the new flags from changes 3 and 4.
- Install the rule only when the site names a Tendril user, for example `TENDRIL_USER`. Tendril's own install creates its user and service. Trellis owns only the sudoers rule and the firewall opening.

Open decision for the operator. The operator can also file a task by hand, with no gardener behind it. The broker rule allows `--as <agent>` only, so Tendril cannot act as the operator. Giving Tendril's user full `trellis` would make Tendril root-equivalent through the `docker` group. The proposal is an owner agent instead, such as `tendril-root`, whose profile's `spawn` grant lists the profiles that hand-filed tasks may use. It owns those sprouts and never needs to run. Check whether `--as` works for an agent that has no running container, and say what Trellis needs for that.

Check: as the Tendril user, `sudo -u trellis trellis --as <gardener> spawn <profile> <name>` succeeds for a profile in the gardener's `spawn` grant, and fails for one outside it. Any subcommand not in the list is refused by sudo.

## 3. Tags at spawn

Tendril tags each agent with its goal and task, to add up cost per goal and to find a goal's agents. ADR 0032 plans this as **labels**. The operator chose the name **tags**, which also keeps them apart from the Docker labels Trellis already sets (`trellis.role`, `trellis.profile`). Rename labels to tags where ADR 0032 mentions them.

Build:

- `trellis spawn <profile> <name> --tag <key>=<value>`, repeatable. Validate each tag with an anchored regex, for example `^[a-z][a-z0-9_-]{0,31}=[A-Za-z0-9._-]{1,64}$`, and cap the count.
- Store the tags in the agent's directory, beside the ownership record.
- An agent spawned by a tagged agent inherits its owner's tags, as ADR 0032 says for labels. A tag given at spawn overrides an inherited tag with the same key.
- `status --json` gains a `tags` object per agent. This is a schema 1 addition.
- Put the tags in the agent's gateway key metadata, so the access log carries them with each LLM call's cost.

Check:

- An agent spawned with `--tag goal=G-12 --tag task=T-345` shows both tags in `status --json`.
- An LLM call from that agent writes an access-log line that includes `goal=G-12`.
- A child it spawns inherits `goal=G-12`.
- A malformed tag is refused before Docker runs.

## 4. Runs that survive a Tendril restart

Tendril's UI shows a sprout's transcript live. A Tendril restart must not lose a run or start a second one. The research is in `docs/research/live-output.md` in the Tendril repo. Its main findings:

- `trellis run <agent> --json` already streams. It passes pi's `--mode json` lines through `docker exec` (`lib/trellis/workspace.sh`, `cmd_run`). Measured with pi 1.10.0 against a stub model, text deltas arrived 0.5 s apart.
- pi-claude agents run Claude Code through pi's bridge (ADR 0017), so every profile produces pi's event format. Trellis never parses Claude Code's `stream-json`.
- When the reader goes away, pi exits 1 (measured). A slow reader stalls it (read in source). So a Tendril restart today kills every run in progress.
- In JSON mode, pi exits 0 even when the model call fails (measured). Success is the last assistant `message_end`'s `stopReason`.
- The stream is about 18 times the raw output (measured). One bash call that printed 111 KB produced a 2.05 MB stream. `agent_end` repeats the whole transcript in one line.

Build `trellis [--as <caller>] run <agent> --json --id <run> [--from <line>] [--in <repo>] < task.md`:

- `<run>` matches `^[0-9a-z]{1,32}$`. `<line>` is a positive integer and defaults to 1.
- If run `<run>` does not exist on the agent, Trellis saves stdin as the task and starts the run detached. If it exists, Trellis ignores stdin.
- Either way, the command prints the run's log from line `<line>` and follows it until the run ends. The same command reattaches after a crash, so the run starts at most once.
- Exit 0 means the run ended with an exit record. pi's own code means pi failed. Exit 4 means the run is lost, because the runner is gone with no exit record.
- Without `--id`, `run` behaves exactly as today.

Mechanism (proposed, change it if you find better). A new image script, `images/pi/trellis-run`, runs as uid 10001 in the container. It keeps each run in `/home/pi/.pi/agent/trellis/runs/<run>/` on the state volume:

- `task.md`, written to a temp file and renamed, which is the commit point.
- `events.jsonl`, with a `trellis_run` first line, then pi's lines unchanged, then a `trellis_exit` last line.
- `stderr`.
- `lock` and `pid`. The runner holds `flock` on `lock` while pi runs.

`trellis-run start` launches pi with `setsid`, writing to the file, and returns at once. pi then belongs to the container, not to the `docker exec` client, and a file never applies backpressure. `trellis-run follow` runs `tail -n +<line> --pid=<runner pid> -f events.jsonl`. The run's state comes from the files:

| On disk | State |
|---|---|
| lock held | running |
| exit record present | ended |
| no lock, `trellis_run` line, no exit record | lost |
| directory with no `trellis_run` line | not started, so start it |

`start` deletes run directories older than 7 days. Gardeners keep their containers between runs, so their runs pile up otherwise.

The two records Trellis adds:

```json
{"type":"trellis_run","format":"pi-json","run":"r7k2m9","agent":"g12-sprout-3","started":"2026-12-20T09:18:25Z"}
{"type":"trellis_exit","code":0,"finished":"2026-12-20T09:24:02Z"}
```

Trellis does not parse or rewrite pi's lines. Every line is untrusted agent output. A future non-pi kind gets a new `format` value, and Tendril adds a parser for it.

Extend change 2's sudoers rule with `( --json --id [0-9a-z]+( --from [0-9]+)?)?` on `run`.

Check:

- Start a run, kill the reading process partway through, then reissue the command with `--from <next line>`. The run finishes, the log has no gap and no repeated line, and pi started once.
- Restart the container during a run. The next `run --id` exits 4.
- Without `--id`, `tests/run.sh`'s existing `run` tests pass unchanged.

`TODO`s from the research:

1. Capture a live pi-claude stream on the host, to confirm it matches pi's format.
2. Find out what today's `run` does when its client dies, crash or stall, under `runsc`.
3. Check that `setsid`, `flock`, and `tail -f --pid` work under gVisor.
4. Confirm that sudo allocates no pty when Tendril runs it.
5. Measure the real size of run logs.
6. Decide how to cancel a run. Tendril needs this to stop a gardener or a sprout.

## 5. Gardeners stay between runs

Destroying an agent destroys everything it owns (ADR 0032). A gardener owns its sprouts, so Tendril must not destroy a gardener while its sprouts run. Tendril keeps a gardener's memory in its own database, so the gardener needs no persistent home (ADR 0018).

The simplest version needs no Trellis change. The gardener's container stays up between runs, and Tendril runs it with change 4 for each wake. `TODO`: measure an idle pi container's memory on the host. If many idle gardeners cost too much, add per-agent `trellis stop <agent>` and `trellis start <agent>`, and record that in an ADR.

Check: with an idle gardener, a wake runs `run --id` on the same container twice in a row, and its sprouts are untouched between runs.

## Not to build

The mailbox and message triggers in ADR 0032 are covered in Tendril by comments on goals and tasks and by Tendril's wakes. The operator agreed that Trellis waits on both until something other than Tendril needs them. Note that in ADR 0032's open items.
