# CLAUDE.md

This repo holds two projects side by side. Work inside the one you are changing, and read its own notes first:

- `trellis/`: read `trellis/CLAUDE.md`. Its invariants hold for everything under `trellis/`.
- `tendril/`: read `tendril/docs/design.md`; `tendril/docs/host.md` for how it runs on the host.

Paths in each project's docs are relative to that project's folder: `tests/run.sh` means `trellis/tests/run.sh`.
Run the checks of every project a change touches (`trellis/tests/run.sh`, `tendril/scripts/check.sh`) before
committing. A change to how they talk to each other (Tendril's sudoers rule, the MCP route, profiles and grants) is
one pull request that touches both.
