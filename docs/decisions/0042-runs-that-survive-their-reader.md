# 0042: Runs that survive their reader

Date: 2026-12-20 · Status: accepted. No invariant in `CLAUDE.md` changes.

## Context
Tendril (ADR 0039) shows a sprout's transcript live, and a Tendril restart must neither lose a run nor start a
second one. Its research (`docs/research/live-output.md` in the Tendril repo) found:
- `trellis run <agent> --json` already streams pi's `--mode json` lines through `docker exec`. Measured with pi
  1.10.0 against a stub model, text deltas arrived 0.5 s apart.
- pi-claude agents run Claude Code through pi's bridge (ADR 0017), so every profile produces pi's event
  format; trellis never parses Claude Code's `stream-json`.
- When the reader goes away, pi exits 1 (measured); a slow reader stalls it (read in source). So a Tendril
  restart today kills every run in progress.
- In JSON mode pi exits 0 even when the model call fails (measured): success is the last assistant
  `message_end`'s `stopReason`, which only the reader can judge.
- The stream is about 18 times the raw output (measured: a bash call printing 111 KB made 2.05 MB), and
  `agent_end` repeats the whole transcript in one line.

## Decision
`trellis [--as <caller>] run <agent> --json --id <run> [--from <line>] [--in <repo>] < task.md`, and
`trellis [--as <caller>] run <agent> --id <run> --cancel`. Without `--id`, `run` is unchanged.
- `<run>` matches `^[0-9a-z]{1,32}$`; `<line>` is a positive integer, 1 by default.
- A new image script, `images/pi/trellis-run`, runs as uid 10001 in the container and keeps each run in
  `/home/pi/.pi/agent/trellis/runs/<run>/` on the state volume: `task.md` (written to a temporary file and
  renamed), `events.jsonl` (a `trellis_run` line, pi's lines unchanged, a `trellis_exit` line), `stderr`,
  and `lock` and `pid` (the runner holds an flock on `lock` while pi runs).
- `attach` takes `start.lock`, starts the run if `events.jsonl` has no `trellis_run` line (stdin is its
  task; otherwise stdin is ignored), and releases it once the runner holds its lock, so concurrent attaches
  start a run once. The runner is started with `setsid`: pi belongs to the container, not to the
  `docker exec` client, and writes to a file, which never pushes back. Then `attach` prints the log from
  `<line>`, and while the lock is held follows it (`tail -f --pid=<runner>`).
- State comes from the files: lock held, running; exit record, ended; a `trellis_run` line with neither,
  lost (the container restarted); no `trellis_run` line, not started.
- Exit 0: the run ended and pi exited 0. **5**: it ended otherwise (pi failed, or it was cancelled); pi's
  own code is in the exit record. 4: lost. (Not pi's code itself, as first proposed: it could collide with
  trellis's 3, refused, and 4.) Exit 0 means pi exited 0, not that the model call succeeded: the reader
  judges that from the last `message_end`.
- `--cancel` signals the runner's process group with TERM, and after 10 s KILLs the group's processes but
  the runner, which then writes the exit record with `"cancelled":true`. A run that has ended is left.
- `attach` deletes run directories untouched for 7 days that aren't running: gardeners keep their
  containers between runs (ADR 0043), so their runs would pile up.
- The two records trellis adds; it never parses or rewrites pi's lines, all of which are untrusted:
  `{"type":"trellis_run","format":"pi-json","run":"r7k2m9","agent":"td-g12-t345","started":"..."}` and
  `{"type":"trellis_exit","code":0,"cancelled":false,"finished":"..."}`. A future non-pi kind gets a new
  `format`.
- Tendril's sudoers rule (ADR 0040) allows `run <agent>` with `--json --id <run> [--from <line>]` or
  `--id <run> --cancel`, in that order, then `[--in <repo>]`. The broker's rule doesn't.

## Consequences
- A reader counts complete lines: one killed mid-line resumes with `--from` the first line it didn't finish.
- The files are on the agent's own volume, writable by its uid: the agent can forge an exit record, hold the
  lock, or make a run directory first. It can spoil only its own runs; the exit code is the agent's claim,
  and a goal's cost comes from the gateway's access log (ADR 0041), never from `events.jsonl`.
- Natively tested (tests/test_trellis_run.py, a fake pi): a reader killed part-way and reattached with
  `--from` gets every line once and pi starts once; four concurrent attaches start it once; a runner killed
  with its group (as by a restart) is lost, exit 4, and never restarted; cancel, and its escalation.
- `TODO`s, on the host (from Tendril's research):
  1. Capture a live pi-claude stream, to confirm it matches pi's format.
  2. What today's `run` does when its client dies or stalls, under `runsc`.
  3. VERIFIED 2026-12-21 on the host (a one-off script, on a throwaway pi-sealed agent): `setsid`, `flock` and
     `tail -f --pid` work under gVisor. A reader killed after 3 lines; `--from 4` gave the rest, pi ran
     once, exit 0. A `recreate` during a run: the next attach exits 4, not restarted. `--cancel`: the
     waiting reader exits 5 within 1 s.
  4. That sudo allocates no pty when Tendril runs it.
  5. The real size of run logs. Measured once: a short run (one bash tool call, about 20 s) was 51 KB in
     81 lines, about 630 bytes a line. `TODO`: measure a real Tendril task.
