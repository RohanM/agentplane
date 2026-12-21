# 0040: Principals, and Tendril's sudoers rule

Date: 2026-12-20 · Status: accepted. No invariant in `CLAUDE.md` changes.

## Context
Tendril (ADR 0039) starts and controls agents through `trellis --as <agent>`, so trellis checks that agent's
grants, ownership and the no-escalation rule, and Tendril never repeats a grant check. Gardeners own their
sprouts, so Tendril can act as a gardener to spawn, run and destroy its sprouts. But someone has to spawn the
gardeners and run them:
- `--as` takes an agent. The operator isn't one, and Tendril must not act as the operator: full `trellis`
  is root-equivalent through the `docker` group (`attach`, `push`, `github-token`), and Tendril is a web UI.
- An agent can't run itself (`--as g run g` is refused: `run` doesn't accept `self`).
- If the operator spawned each gardener by hand, Tendril couldn't create goals on its own, and couldn't
  run the gardeners it was given.

An owner agent would fix both, but it needs a container it never uses.

## Decision
- A **principal**: an identity that holds a profile's grants for `trellis --as`, with no container, token,
  unit or gateway key. `trellis principal add <name> <profile>`, by the operator alone, writes
  `$AGENTS_DIR/<name>/` with `profile`, `owner` (`operator`) and a `principal` mark. `trellis destroy <name>`
  removes it and everything it owns, as for an agent.
- `--as` accepts a principal where it accepts an agent: it checks only the agent directory's `token` or
  `principal` file and `profile`, never Docker. So `--as` needs no running container.
- A principal can't call an LLM or MCP (no key), can't be run, recreated or spawned over, and no agent
  controls it (its owner is the operator). `status --json` lists it with kind `principal` (a schema 1
  addition), `container` null, `unit` `none`.
- Tendril acts as its principal: `--as td spawn <gardener-profile> g12` makes `td-g12`, which owns
  `td-g12-t345`. The principal's profile caps what Tendril may start: which profiles, how many
  (`spawn_max`), and, through the no-escalation rule, everything beneath.
- `host/sudoers.d/trellis-tendril`, installed when `site.env` names `TENDRIL_USER`, lets that user run
  `trellis --as <TENDRIL_PRINCIPAL>(-...)?` for `spawn`, `run`, `status --json`, `destroy`, `bundle-in` and
  `bundle-out`. Because trellis names a child `<owner>-<suffix>`, the prefix confines Tendril to its own
  tree. `install.sh` refuses the user if it is in the `docker` or `trellis` group. Tendril's own install
  creates its user and service.

## Consequences
- The first profiles (operator, 2026-12-21): `tendril` for the principal, which spawns `gardener`s (Claude
  Opus, up to 5 sprouts of `pi-dev` or `pi-claude`). Its `spawn_max` is 100, the highest trellis takes, so
  `MAX_AGENTS` is the cap; it counts sprouts too, so Tendril must leave room for them. A model chosen at
  spawn comes later.
- A compromised Tendril can spawn, run and destroy within its principal's limits and burn its agents'
  budgets. It can't act as any agent outside `td-*`, change profiles, the gateway or secrets, or reach
  `kill-all`.
- The operator must not give their own agents names that start with the principal's: Tendril could act as
  them. `site.example/site.env` says so.
- A principal counts towards `MAX_AGENTS` (it has a `profile`), though it uses no resources.
- Names: with a two-letter principal, a gardener's sprout's child is still well inside the 31-character
  limit (`td-g12-t345-x`).
- `TODO`: on the host, as the Tendril user, `sudo -n -u trellis trellis --as td spawn <profile> g1` succeeds
  for a profile in the principal's `spawn` grant and is refused (exit 3) for one outside it, and
  `sudo -n -u trellis trellis --as td recreate td-g1` is refused by sudo.
