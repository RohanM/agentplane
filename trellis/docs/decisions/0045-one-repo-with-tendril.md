# 0045: One repo with Tendril

Date: 2026-12-21 · Status: accepted. No invariant in `CLAUDE.md` changes; its paths are now under `trellis/`.

## Context
Tendril (ADR 0039) began in a repo of its own, by the operator's choice (ADR 0038), with no reason of security.
Since then most changes to either needed a change to the other: ADRs 0039 to 0043 and Tendril's phases, then ADR
0044 with Tendril's host setup. Each pair was two pull requests that had to merge and deploy together, and nothing
checked that Tendril's commands still matched Trellis's sudoers rule for it. For Tendril's agents to work on
Tendril, a second repo also needed its own GitHub App install, `GITHUB_REPOS` entry, grants, ruleset and CI.

## Decision
- One repo with `trellis/` and `tendril/` side by side; the operator chose that over Tendril in a subfolder of
  Trellis. Tendril's history came in under `tendril/`; Trellis's files moved, so `git log --follow` traces them.
- `install.sh` installs only `trellis/` (it copies its own folder), never `tendril/`.
- `trellis-deploy` (ADR 0044) runs `trellis/install.sh` from its clone. A commit on `main` that changes only files
  under `tendril/` needs no approver: nothing in it runs as root. Any other commit still does, `.github/` included.
- The one required check, `tests`, runs `trellis/tests/run.sh` and then `tendril/scripts/check.sh`.
- The repo keeps its GitHub App install, grants and ruleset: the `sprout` profile's push grant covers Tendril too.
- Renamed by the operator to `pergola` the same day. Its short name in grants, `GITHUB_REPOS` and Tendril's `--repo`
  is `pergola` too, so an agent's checkout is `/workspace/pergola`. Tendril's host setup maps it, and drops the
  old `trellis=<owner>/trellis`.

## Consequences
- An agent with push works on both, in one checkout; a root `CLAUDE.md` points it to each project's notes.
- CI takes longer: Tendril's Rust build and browser tests run on every pull request.
- Checkouts made before the move keep their gitignored `site/` and `tmp/` at the top; `trellis/site/` is the new
  place, and after Tendril's host setup `/etc/trellis/site.env` is the site config anyway.
- Tendril's dispatcher tests check every command they make Tendril send Trellis against
  `host/sudoers.d/trellis-tendril`, read from `trellis/`: a change to either side that breaks the other fails CI.
