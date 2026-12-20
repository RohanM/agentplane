# 0043: Gardeners stay between runs

Date: 2026-12-20 · Status: accepted. No trellis change; no invariant in `CLAUDE.md` changes.

## Context
A Tendril gardener (ADR 0039) holds a long-running goal and is woken on events. Destroying an agent destroys
everything it owns (ADR 0032), and a gardener owns its sprouts, so Tendril must not destroy a gardener between
wakes while its sprouts run. Tendril keeps a gardener's memory in its own database, so the gardener needs no
persistent home (ADR 0018).

Measured 2026-12-20 on the host: an idle pi agent (`lead`, pi-lead: pi's terminal UI idle in tmux) used
138 MiB of memory as `docker stats` reports it under runsc, and about 0.1% of one CPU (three samples, 5 s
apart; one earlier sample showed 7.6%). The host has 12.6 GiB, 8.2 GiB available.

## Decision
- A gardener's container stays up between runs. Each wake is a `trellis --as <principal> run <gardener>
  --json --id <run>` (ADR 0042) on the same container, so its sprouts are untouched.
- No per-agent `trellis stop` and `start`: at about 140 MiB, `MAX_AGENTS` (site.env) limits idle gardeners
  long before memory does.

## Consequences
- Run directories accumulate on the gardener's state volume; `trellis-run` prunes those untouched for 7 days
  (ADR 0042).
- If many idle gardeners become a cost, add `trellis stop <agent>` and `trellis start <agent>` in a new ADR.
- `TODO`: measure a gardener's memory during and after a run on the host (a run starts a second pi process
  beside the idle one in tmux), and whether `docker stats` under runsc counts gVisor's own memory.
