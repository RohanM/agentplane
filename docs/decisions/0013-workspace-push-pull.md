# 0013: Moving files into and out of a workspace (`agentctl push` / `pull`)

Date: 2026-12-13 · Status: accepted (not yet run on the host)

## Context
An agent's workspace (`/var/lib/agentplane/agents/<name>/workspace`) belongs to uid 10001, mode 0750,
inside agentplane's 0750 agent directory. Neither the operator nor agentplane can read or write it. To
hand an agent a checkout (e.g. of this repo, for a review) or get its work back, the only route was root
on the host (`sudo cp` + `chown`), outside agentctl. Agents can't fetch private repos themselves (no
credentials; a `sealed` agent has no egress).

A git bundle was considered and rejected as the transport: it carries only git repos. A gzipped tar
carries anything, and a repo's history travels with it when `.git` is included.

## Decision
- `agentctl push <agent> < files.tgz` unpacks the archive over `/workspace`, replacing files with the
  same paths. `agentctl pull <agent> > files.tgz` writes all of `/workspace` to stdout.
- Both work for either agent kind, on a running container. Data goes over stdin/stdout only, and the
  only argument is the validated agent name. Paths and tar flags are fixed.
- tar runs inside the agent's own container (`docker exec`), as the agent's uid, under gVisor. No root,
  no chown step, and the host never parses an archive on agentplane's behalf.
- push uses `--no-same-owner --no-same-permissions`. GNU tar already strips absolute paths and refuses
  members containing `..`.

## Consequences
- **push is low-risk.** The archive comes from the operator and is unpacked in the sandbox. A hostile
  archive could at most write into the agent's own `/workspace`, which the agent can do anyway.
- **pull output is untrusted.** The agent may have been prompt-injected (ADR 0011). Unpack it into an
  empty directory, as yourself, and look before using it (`tar -tzvf`). **Never run git inside a repo
  from a pulled archive:** an agent-written `.git/config` (`core.fsmonitor`, `core.hooksPath`, ...) runs
  code as you on the next `git status`, and `safe.directory` doesn't help because the files are yours.
  To bring commits back, have the agent write a bundle (`git bundle create /workspace/out.bundle
  <branch>`) or patches (`git format-patch`), and `git fetch` the bundle or review the patches from your
  own repo. A bundle carries objects and refs only, never config or hooks.
  ADR 0020 adds this as `agentctl bundle-in`/`bundle-out` and `bin/agent-fetch`.
- No size limit. Workspaces have no disk quota (true before this ADR, too): a large push, or an agent
  filling its workspace, uses host disk. Quotas are still open.
- Typical use: `git clone -q <repo> /tmp/x && tar -czf - -C /tmp x | sudo -u agentplane agentctl push
  <agent>` (a fresh clone leaves out untracked and gitignored files, e.g. `tmp/`).
