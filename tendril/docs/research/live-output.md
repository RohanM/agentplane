# Live run output for Tendril: what Trellis can stream, and how

Goal: Tendril's web UI shows a running sprout's or gardener's transcript live (assistant text, tool calls, tool results, the final result) and survives a Tendril restart mid-run. Design item 4 in `docs/design.md` asks Trellis for this.

Short answer: the stream already exists. `trellis run <agent> --json` passes pi's `--mode json` JSONL straight through, every pi profile (pi-claude included) produces the same format, and pi writes one event per line as it happens (measured). What is missing is durability. pi dies with exit 1 the moment its stdout reader goes away (measured), so a Tendril restart loses the run. The recommended Trellis change is small: a run id, a per-run event log on the agent's state volume written by a detached runner, and a `--from <line>` replay. No normalization in Trellis.

Labels: **measured** (I ran it), **read** (read in source or docs, with location), **inferred**.

Trellis is read at `origin/main` = `e6c15d9` (after `git fetch`). The pinned pi is in `<trellis checkout>/tmp/test-cache/pi-modules-09d255701e85298b/node_modules`, at the lockfile's versions (pi-coding-agent 1.10.0, pi-claude-bridge 0.13.3, claude-agent-sdk 0.3.321). Probe scripts and captured streams are in `/tmp/claude-1000/s/302304422200/scratchpad/proto/`.

---

## 1. How `trellis run` works today

**Pinned versions** (read, `versions.env`): `PI_VERSION=1.10.0` (`images/pi/package.json` also pins `pi-claude-bridge 0.13.3`), `CLAUDE_CODE_VERSION=2.1.321` (the binary bundled with the Agent SDK, pulled in by the bridge), `ZEROCLAW_VERSION=v0.9.0`, `AGENTGATEWAY_VERSION=v1.8.1`, `NODE_IMAGE=node:24.24.0-bookworm-slim@sha256:115c…`, `GVISOR_VERSION=20261207.4`, `GH_VERSION=v2.108.0`, `BLOCKY_VERSION=v0.38.0`.

**CLI path** (read):
- `bin/trellis:111` dispatches `run` to `cmd_run`. With `--as`, `lib/trellis/policy.sh:67` first checks `as_control` and then calls the same `cmd_run`.
- `lib/trellis/workspace.sh:21-44` is `cmd_run`. Usage is `trellis run <agent> [--json] [--in <repo>] < task.md`. It validates the names, refuses non-pi agents ("run works only for pi agents"), refuses a terminal on stdin, and checks that `pi-<name>` is running. Then it does `exec docker exec -i [-w /workspace/<repo>] pi-<name> trellis-pi --print` (or `--mode json` with `--json`).
- It uses `docker exec`, not tmux. The tmux session `main` (`images/pi/pi-session`) is the container's interactive pi for `trellis attach`, and a run never touches it. Each run is a fresh pi process in the same container. pi saves it as a session in the state volume (`/home/pi/.pi/agent`, host `$AGENTS_DIR/<name>/state`), so `attach` can `/resume` it.
- `images/pi/trellis-pi` adds the model, skills, the todo and subagent extensions, and for Claude profiles `-e pi-claude-bridge --provider claude-bridge --model $TRELLIS_CLAUDE_MODEL`, then runs `exec pi …`.
- What it captures: nothing. Trellis `exec`s into `docker exec`, so the caller gets pi's stdout and stderr directly, and the exit code is pi's. `--print` prints only the final assistant text. `--json` prints pi's whole event stream.

**Broker** (read, `bin/broker.py`):
- The `run` tool (lines 290-315) inserts a `jobs` row in SQLite with one running job per (caller, agent), at most 4 per caller and 8 in all. It starts a thread and returns a job id at once.
- `run_job` (317-339) runs `sudo -n -u trellis trellis --as <caller> run <agent> [--json] [--in <repo>]` with the input on stdin. It keeps only the **last 64 KiB** of stdout (`MAX_OUTPUT`) and 8 KiB of stderr, and stores them when the job ends.
- `result` (341-355) returns state, exit code and that tail. Nothing streams. A job still running when the broker restarts is marked `lost` (line 251), and its pi is not tracked.
- The sudoers rule for the broker already allows `run <agent>( --json)?( --in <repo>)?` (`host/sudoers.d/trellis`, last line).

## 2. What pi emits non-interactively

**Modes** (measured, `pi --help` of the pinned 1.10.0, run offline): `--mode <mode>  Output mode: text (default), json, or rpc` and `--print, -p`.

**JSON mode** (read, `docs/json.md` in the pinned package):
- The framing is strict JSONL: one object per LF. Split on LF only, not on U+2028. stdout is reserved for JSONL and diagnostics go to stderr.
- The first record is a session header `{"type":"session","version":3,…}`. Then come session events: `agent_start/agent_end/agent_settled`, `turn_start/turn_end`, `message_start/message_update/message_end`, `tool_execution_start/update/end`, `queue_update`, `compaction_start/end`, `auto_retry_start/end`, `summarization_retry_*`, `entry_appended`, `session_info_changed` and `thinking_level_changed`.
- `message_update.assistantMessageEvent` is one of `text_start|text_delta|text_end`, `thinking_start|thinking_delta|thinking_end`, `toolcall_start|toolcall_delta|toolcall_end`. Updates are delta-only, and `message_end` is the authoritative message.
- The TypeScript type is `JsonAgentSessionEvent` (exported).

**RPC mode** is the same event shapes over a long-lived bidirectional protocol, with no header (read, `docs/json.md`, `docs/rpc.md`). It isn't needed here.

**Streaming** (read, `dist/modes/print-mode.js:62-70`): each event is `writeRawStdout(JSON.stringify(toJsonEvent(event)) + "\n")` at the moment it happens. The agent loop awaits stdout backpressure, so **a reader that stops reading stalls the agent**. A failed write calls `process.exit(1)` (`dist/core/output-guard.js:71-73`).

**Measured, real pi 1.10.0 against a stub OpenCode Go server** (`proto/stream_probe.py`, output `proto/timing-opencode.txt`). The stub streams three text chunks 0.5 s apart, then a `bash` call `echo one; sleep 1; echo two`. The lines arrived as they happened:
```
 0.51s message_update text_delta     1.00s text_delta     1.50s text_delta
 2.00s toolcall_start ... 2.03s message_end (assistant, stopReason toolUse)
 2.03s tool_execution_start bash   2.06s tool_execution_update ("one\n")   3.06s update ("one\ntwo\n")   3.06s tool_execution_end
 4.08s agent_end   4.09s agent_settled   exit 0
```
- The task went in on stdin with `--mode json` and no `-p` (as `cmd_run` does), and that works.
- Every line starts with `{"type":"` (measured).

**Findings from the probes that matter for Tendril:**
- **Exit code is 0 even when the model call fails** (measured, `proto/stream_probe_err.py`: the stub answers 400, pi exits 0, and the last assistant `message_end` has `"stopReason":"error","errorMessage":"400: …"`). In the source, only text mode turns `stopReason` error into exit 1 (`print-mode.js` ~114-131). Tendril must read the outcome from the last assistant `message_end.stopReason` (`stop`, `length`, `error`, `aborted`), not from the exit code.
- **pi exits 1 with EPIPE as soon as its stdout reader closes** (measured, `proto/stream_probe_epipe.py`: the reader closed after 10 lines at 0.49 s, and pi exited 1 at 1.00 s). With today's `run`, a Tendril restart kills or stalls every in-flight run. See section 5.
- **Size amplification is large** (measured, `proto/sample-big.jsonl`). One bash call that printed 3000 lines (111 KB) produced a **2.05 MB** stream. That breaks down as follows:
  - `tool_execution_update` made up 1.38 MB in 21 lines. Each is a cumulative snapshot of pi's bounded tail, which plateaued at about 106 KB a line.
  - The final result appears five times: `tool_execution_end` at 216 KB (because `structuredContent.output` holds the full 110 KB), the `toolResult` `message_start` and `message_end`, `turn_end.toolResults`, and `agent_end.messages`.
  - Updates are throttled to one per 100 ms per running bash (read, `BASH_UPDATE_THROTTLE_MS = 100`, `dist/core/tools/renderers/bash.js:15`). The worst case is about 1 MB/s during a chatty build (inferred).
  - `agent_end` repeats every message of the run, so it is one line the size of the whole transcript.
- **The system prompt is in the stream.** A `message_start/message_end` with `role:"system"` of about 5.7 KB each opens every run (measured). It holds no secret (the gateway holds them), but Tendril should not render it as a transcript entry.
- **Quirk:** the assistant `message_start` already carried the first chunk's text (`"content":[{"type":"text","text":"Let me "}]`), and the next `text_delta` repeated `"Let me "` (measured; the docs show `content: []`). The UI should build assistant text from deltas only, starting empty, and replace it with `message_end`.

## 3. Claude Code's stream-json, and whether pi-claude uses it

**pi-claude runs Claude Code through pi**, so Trellis never sees Claude Code's stream:
- `images/pi/trellis-pi` loads `pi-claude-bridge` when `TRELLIS_CLAUDE_MODEL` is set (read).
- ADR 0017 chose the bridge, which runs Claude Code via the Agent SDK (read, `docs/decisions/0017-pi-claude-bridge.md`).
- The bridge starts the SDK query with `includePartialMessages: true` (read, `pi-claude-bridge/src/index.ts:2096`). It converts Claude Code's `stream_event` deltas into pi's `text_delta`, `toolcall_start` and `toolcall_end` (`index.ts:1060, 1228, 1241, 1290`).
- pi executes the tools itself. The bridge exposes pi's tools to Claude Code as an in-process MCP server and ends pi's turn with `stopReason: "toolUse"` (`src/mcp-server.ts` header; `index.ts:1049-1051, 1478-1481`).
- So `trellis run --json` on a pi-claude agent yields the same pi event schema as on an OpenCode Go agent (read). There is no live capture of it yet (TODO 1).

**For reference** (measured, `claude --help` of the locally installed 2.1.353, newer than the pinned 2.1.321):
- `--output-format stream-json` gives realtime streaming with `--print`. `--include-partial-messages` adds partial chunks. `--verbose` is required alongside it with `-p`, from my knowledge of Claude Code (inferred, not checked on 2.1.321).
- The event union is `SDKMessage` (read, `@anthropic-ai/claude-agent-sdk/sdk.d.ts:5672`). Its main members are:
  - `system` (subtype `init` and others)
  - `assistant` (complete Anthropic message)
  - `user` (tool results)
  - `stream_event` (raw Messages API SSE events: `message_start`, `content_block_delta`, …)
  - `result` (final text, `total_cost_usd`, usage, `is_error`)
  - about 35 rarer types (`rate_limit_event`, `compact_boundary`, `tool_progress`, hook and task events, …)
- None of this needs to reach Tendril while every Claude profile goes through pi.

## 4. ZeroClaw

It doesn't matter for runs. `cmd_run` refuses any non-pi agent (read, `workspace.sh:36`), and Tendril runs only pi profiles.

## 5. Design options and recommendation

**Constraints:**
- (a) Tendril runs `sudo -u trellis trellis --as <agent> run …` as a child process and reads stdout.
- (b) Trellis accepts fixed subcommands and validated names only (ADR 0028), and the sudoers rule is an anchored regex.
- (c) A Tendril restart must not lose or duplicate a run (design phase 4: "Restarting Tendril during the run leaves one sprout and not two").
- (d) Agent output is untrusted.
- (e) Size.

| Option | Live | Survives Tendril restart | Trellis work | Notes |
|---|---|---|---|---|
| A. `run --json` as is, Tendril persists lines | yes (measured) | **no**: pi exits on EPIPE (measured) or stalls on backpressure (read); the run is lost | none | Fine for phases 1-3. On restart, Tendril can only destroy the sprout and retry the task. |
| B. Trellis normalizes pi and Claude events into its own schema | yes | no (same pipe) | parse untrusted JSON in bash or Python | Only one producer format exists (section 3), so this duplicates pi's schema for no gain and adds a parser of agent output to Trellis. |
| C. Raw stream plus a per-line envelope (`{"seq":n,"event":<raw>}`) | yes | no on its own | splice raw text into JSON | Unsafe without parsing: a corrupt line breaks the envelope. A line number gives the same seq for free. |
| **D. Durable run log + replay** | yes | **yes** | about 50 lines (one image script plus `cmd_run` flags) | **Recommended.** |
| E. Broker streams (MCP progress, or a `log` tool) | partial | broker restart marks jobs lost | larger | Tendril doesn't go through the broker. Revisit if gardeners need to watch sprouts. |

### Recommendation: D, the durable run log, with pi's events passed through

**Interface.** It is one subcommand with fixed flags and validated values, and it is idempotent:

```
trellis [--as <caller>] run <agent> --json --id <run> [--from <line>] [--in <repo>] < task.md
```
- `<run>` matches `^[0-9a-z]{1,32}$`. Tendril's `RunId` goes in as it is.
- `<line>` is a positive integer, default 1.
- If run `<run>` does not exist on the agent, Trellis creates it from stdin and starts it detached. If it exists, stdin is ignored.
- Either way, the command then prints the run's log from line `<line>` and follows it until the run ends.
- Exit codes:
  - 0: the run ended with an exit record. Success is still in `message_end.stopReason`.
  - The runner's code: pi itself failed.
  - 4: lost. The runner is gone with no exit record, for example because the container restarted.
- Without `--id`, `run` behaves exactly as today. The operator's terminal and the broker are unchanged.
- The sudoers addition for the Tendril user extends the broker's `run` alternative with `( --json --id [0-9a-z]+( --from [0-9]+)?)?`.

**Mechanism.** A new image script, `images/pi/trellis-run`, runs as uid 10001 inside the container. Its files sit on the state volume, so they outlive a container restart:
```
/home/pi/.pi/agent/trellis/runs/<run>/
  task.md        written to task.md.tmp, then renamed: the commit point
  events.jsonl   line 1 is trellis_run, then pi's lines verbatim, last is trellis_exit
  stderr         pi's stderr
  lock, pid      the runner holds flock(lock) for pi's whole lifetime
```
- **Start:**
  1. `docker exec -i pi-X trellis-run start <run> [<repo>]` reads stdin into `task.md` if the directory is new.
  2. Under `flock -n lock`, if `events.jsonl` has no exit record and no runner holds the lock, it launches `setsid trellis-pi --mode json < task.md >> events.jsonl 2>> stderr` and appends `{"type":"trellis_exit",…}` when pi exits.
  3. It returns at once. The pi process belongs to the container, not to the `docker exec` client, so Tendril dying does nothing to it.
  4. pi writes to a file, so backpressure never stalls it.
- **Follow:** `docker exec pi-X trellis-run follow <run> <line>` runs `tail -n +<line> --pid=<runner pid> -f events.jsonl`, then exits with the code from the exit record, or 4 if there is none.
- **Run state** comes from what exists on disk, so every crash point is recognizable:

  | On disk | State |
  |---|---|
  | lock held | running |
  | exit record present | ended |
  | no lock, `trellis_run` line, no exit record | lost |
  | directory but no `trellis_run` line | not started, so start it |

- **Pruning:** `start` deletes run directories older than 7 days. This matters for gardeners, which are kept between runs. Sprouts lose theirs at destroy.

**Tendril's side:**
1. Commit `Running{agent, run}` in SQLite.
2. Spawn the sprout and `bundle-in`.
3. Run the command above.
4. Store each complete (LF-terminated) line with its line number, and fan it out to the UI over SSE.
5. On restart, reissue the same command for each running task with `--from <last stored line + 1>`. The run is started at most once, whatever point the crash hit.

### Event lines

Trellis passes pi's lines through verbatim and adds exactly two record types of its own: the first line and the last line. Tendril picks its parser from `trellis_run.format`. If a non-pi kind ever appears, it gets a new `format` value and a second parser in Tendril, not a translation layer in Trellis.

Trellis records (proposed shape):
```json
{"type":"trellis_run","format":"pi-json","run":"r7k2m9","agent":"g12-sprout-3","started":"2026-12-20T09:18:25Z"}
{"type":"trellis_exit","code":0,"finished":"2026-12-20T09:24:02Z"}
```

pi records Tendril renders. These are real lines from `proto/sample-opencode.jsonl`, with `usage` objects elided:
```json
{"type":"session","version":3,"id":"01a292be-c331-76a7-a8b2-a21ced388b1a","timestamp":"2026-12-20T09:18:25.077Z","cwd":"/workspace/proj"}
{"type":"agent_start"}
{"type":"turn_start"}
{"type":"message_start","message":{"role":"system","...":"system prompt sections, ~5.7 KB: do not render"}}
{"type":"message_end","message":{"role":"user","content":[{"type":"text","text":"look around"}],"timestamp":1797758305240}}
{"type":"message_start","message":{"role":"assistant","content":[],"provider":"opencode-go","model":"deepseek-v4.1-flash","stopReason":"pending"}}
{"type":"message_update","usage":{},"assistantMessageEvent":{"type":"text_delta","contentIndex":0,"delta":"Let me "}}
{"type":"message_update","usage":{},"assistantMessageEvent":{"type":"thinking_delta","contentIndex":0,"delta":"..."}}
{"type":"message_update","usage":{},"assistantMessageEvent":{"type":"toolcall_start","contentIndex":1,"id":"call_1","toolName":"bash"}}
{"type":"message_update","usage":{},"assistantMessageEvent":{"type":"toolcall_end","contentIndex":1,"toolCall":{"type":"toolCall","id":"call_1","name":"bash","arguments":{"command":"echo one; sleep 1; echo two"}}}}
{"type":"message_end","message":{"role":"assistant","content":[{"type":"text","text":"Let me look around."},{"type":"toolCall","id":"call_1","name":"bash","arguments":{"command":"echo one; sleep 1; echo two"}}],"model":"deepseek-v4.1-flash","usage":{"input":10,"output":2,"cost":{"total":2.7e-06}},"stopReason":"toolUse","durationMs":1597}}
{"type":"tool_execution_start","toolCallId":"call_1","toolName":"bash","args":{"command":"echo one; sleep 1; echo two"}}
{"type":"tool_execution_update","toolCallId":"call_1","toolName":"bash","args":{"command":"echo one; sleep 1; echo two"},"partialResult":{"content":[{"type":"text","text":"one\n"}],"details":{}}}
{"type":"tool_execution_end","toolCallId":"call_1","toolName":"bash","result":{"content":[{"type":"text","text":"one\ntwo\n"}],"structuredContent":{"output":"one\ntwo\n","truncated":false,"exit_code":0,"wall_time_seconds":1}},"isError":false,"durationMs":1023}
{"type":"turn_end","message":{"role":"assistant","...":"same as message_end"},"toolResults":["..."]}
{"type":"auto_retry_start","attempt":1,"maxAttempts":3,"delayMs":2000,"errorMessage":"529 overloaded"}
{"type":"compaction_start","reason":"threshold"}
{"type":"message_end","message":{"role":"assistant","content":[],"stopReason":"error","errorMessage":"400: {\"message\":\"bad request from stub\",\"type\":\"invalid_request_error\"}"}}
{"type":"agent_end","messages":["... every message of the run"],"willRetry":false}
{"type":"agent_settled","aborted":false}
```
The `thinking_delta`, `auto_retry_start` and `compaction_start` lines come from pi's docs, not from the capture. The error `message_end` is from `proto/sample-err.jsonl`.

**How Tendril should map the events.** Tendril decodes into its own Rust enum, with `#[serde(other)]` for unknown types:

| pi event | What Tendril does |
|---|---|
| `text_delta`, `thinking_delta` | Append to the live assistant block. |
| `toolcall_end` or `tool_execution_start` | Show the tool call. |
| `tool_execution_update` | Replace the live output pane (snapshots are cumulative). |
| `tool_execution_end` | Show the result and `isError`. |
| `message_end` (assistant) | Replace the block. Add `usage.cost` to the run's cost. |
| `agent_settled` | The run is settled. The report is the last assistant `message_end`'s text. Success is `stopReason == "stop"`. |
| `message_*` with role `system`, and `agent_end` | Ignore. `agent_end` duplicates everything and can be multi-MB. |

### Weighing the constraints

- **Child process via sudo, reading stdout** (inferred): kept as it is. Tendril still reads JSONL on stdout, and `--from` makes a reattach the same call.
- **Fixed subcommands, validated names** (read, ADR 0028): kept. `--id` and `--from` are fixed flags with anchored-regex values. The script, paths and `tail` arguments are fixed in the image. Only validated tokens reach `docker exec`, as in `cmd_diag` and `cmd_push`.
- **Restart** (inferred from the mechanism; TODO 2 checks it): the run lives in the container, the log on the state volume, and replay starts from any line. Tendril commits only LF-terminated lines, so a half-written last line at a crash is re-read on reattach.
- **Untrusted output:**
  - The whole log, `trellis_*` lines included, is writable by uid 10001. The agent can forge any line, including `trellis_exit`. That is no worse than today, where the agent controls pi's stdout.
  - Tendril treats every line as data. It decides task outcomes from facts it can check: the pushed branch, and cost from the gateway log. It never splices transcript text into another agent's prompt (design.md already says so for comments).
  - In the browser, render text as text: React escapes by default, so no `dangerouslySetInnerHTML`. Render markdown without raw HTML and without loading remote images, because an image URL in agent text would fetch from the operator's browser and could leak data.
  - ADR 0027 F14 (terminal escapes) does not apply to a browser.
- **Size:**
  - Tendril caps a line (say 4 MiB; skip and mark longer ones; `agent_end` is the usual offender).
  - Tendril does not keep `message_update` or `tool_execution_update` lines after their `*_end` arrives, and may sample updates to the browser at about 2 per second.
  - The Trellis log keeps everything. It is on host disk, deleted with sprouts and pruned for gardeners.
  - If chatty builds make logs too big (about 1 MB/s worst case, inferred), the runner can drop lines starting `{"type":"tool_execution_update"` with a prefix filter (every line starts with `{"type":"`, measured). The cost is losing live bash output. Don't do this until a real log shows the need.
- **Broker:** unchanged. One note: with `json: true`, the broker keeps the last 64 KiB, and `agent_end` alone can be bigger, so a broker `result` for a JSON run can be a cut line. That is a problem the base already has, and the broker could adopt `--id` later.

## 6. Not verified (TODO)

1. **pi-claude stream shape live.** Run `trellis run <pi-claude agent> --json < task.md > out.jsonl` on the host and check that it has the same event types, and that `toolName` values are pi's names (`bash`, `read`), not `mcp__…`. This needs the host and a Claude token.
2. **What happens to today's `docker exec` run when its client dies.** Does the in-container pi get EPIPE (measured pi behaviour then: exit 1), or does the daemon stop reading so pi stalls? Check on the host: start `trellis run x --json < t.md | head -5` and see whether `docker top pi-x` still shows the pi run afterwards.
3. **The detached runner under gVisor:**
   - Does a `setsid` child of `docker exec` outlive the exec and get reaped by tini?
   - Does `flock` work on the state bind mount?
   - Does `tail -f --pid` see appends (gVisor inotify; fall back to `---disable-inotify -s 0.2`)?

   Verify with a prototype of `trellis-run` in a pi container on the host.
4. **sudo and a pty.** Check that sudo allocates no pty when Tendril (no tty) runs it, so stdout stays an unbuffered pipe. It already works this way for the broker (inferred). Verify with `sudo -n -u trellis trellis --as x run …` from a systemd service and timestamped lines.
5. **Real log volume.** Measure the bytes per minute of `events.jsonl` during a sprout's actual build and test run before deciding on the update filter.
6. **Cancel.** A detached run no longer dies when Tendril kills its child process. To cancel, Tendril destroys the sprout, as it does after every task anyway. A gardener run would need `trellis-run stop <run>` (SIGTERM to the runner; pi handles SIGTERM, read in `print-mode.js` ~35-48) if the operator wants that. This is a decision for the Trellis agent and the operator, not a fact to verify.
7. **Pinned Claude Code flags.** The `claude --help` evidence is from 2.1.353, not the pinned 2.1.321. It is irrelevant while Claude only runs through pi.
