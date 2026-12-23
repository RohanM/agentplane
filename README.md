# Pergola

Trellis and Tendril, side by side.

Two projects that run one person's software agents on one Linux host.

| | What it is | Start with |
|---|---|---|
| [`trellis/`](trellis/) | The plane: sandboxed agents in gVisor containers, a gateway that holds every secret, and the grants that say who may do what. Bash and Python, installed as root. | [`trellis/README.md`](trellis/README.md) |
| [`tendril/`](tendril/) | The garden on top: goals, tasks and an inbox in a web UI, and the dispatcher that has Trellis's agents work on them. Rust and React, run as its own unprivileged user. | [`tendril/docs/design.md`](tendril/docs/design.md) |

They share a repo so that a change to the contract between them lands in one pull request, and so Tendril's
agents can develop both (Trellis ADR 0045). Each keeps its own docs, checks and decisions.

| Checks | Run from the repo root |
|---|---|
| Trellis | `trellis/tests/run.sh` |
| Tendril | `tendril/scripts/check.sh` |

CI runs both as the one required check, `tests`.
