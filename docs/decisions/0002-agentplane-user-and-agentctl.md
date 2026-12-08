# 0002: Docker access only via a dedicated `agentplane` user and `agentctl`

Date: 2026-12-08 · Status: accepted

## Context
Membership in the `docker` group is effectively root. Putting the operator (`rohan`) in it would make everything running as that user (editor plugins, package installs, Claude Code) root-equivalent.

## Decision
- The system user `agentplane` (no login shell) is the only account in the `docker` group. It owns the stack and runs the systemd units.
- The operator gets one sudoers rule: run `/usr/local/sbin/agentctl` **as agentplane** (not root), with no password.
- `agentctl` accepts only fixed subcommands and validated names. It never passes free-form arguments to docker.

## Consequences
- The operator account stays unprivileged. Privileged setup steps are run by the human, deliberately.
- `agentctl spawn` is also the future broker for agent-initiated spawning (via the gateway), with policy checks in one place.
- Rootless Docker for `agentplane` stays an option. It needs the Ubuntu 24.04 AppArmor userns restriction relaxed, and gVisor has caveats when Docker runs rootless.
