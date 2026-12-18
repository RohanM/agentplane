# 0011: Agents run fully autonomous inside the sandbox

Date: 2026-12-13 · Status: accepted

## Context
The first design gated agents with approvals: ZeroClaw ran at `supervised`, with a shell command
allowlist, and asked over Telegram before shell commands, file writes, `http_request` and every
`claude_code` call. pi, the second agent kind (ADR 0012), has no approval mechanism at all; its own
security page recommends running it in a container instead.

Approvals put a human in the loop on routine actions, and the allowlists are weak boundaries anyway: an
agent with `python3` or `git` in its allowlist can do almost anything a shell can. The boundaries that
hold are the ones outside the agent's process.

## Decision
The security model is: **build a sandbox with guardrails, then give the agent full control inside it.**

- **Guardrails** (unchanged, and where hardening effort goes):
  - gVisor, read-only rootfs, `cap-drop ALL`, `no-new-privileges`, non-root, memory and pids limits
  - only the agent's own workspace and state mounted; no Docker socket
  - network mode per profile: `web` (firewalled egress, logged DNS) or `sealed` (gateway only)
  - no service secrets in the agent (the ADR 0009 Claude token is the one exception)
  - the gateway: per-agent keys, model allowlists, token budgets, logs; and the kill switch
- **Inside:** no approval prompts and no in-agent command allowlists. ZeroClaw runs at `level = "full"`,
  with `allowed_commands = ["*"]`, both approval switches off and `always_ask` empty. pi runs as it is.
- ~~Profiles say `autonomy: full`.~~ Removed 2026-12-18 (maintenance plan item 5): nothing read it, and
  render.py now refuses keys it doesn't know. The ZeroClaw templates set the autonomy.

## Consequences
- An agent acts on whatever reaches it, including prompt-injected instructions from fetched pages. What
  it can do is bounded by the sandbox, the network mode and the gateway, not by its judgement or a human.
- In `web` mode, workspace data and conversation content can be exfiltrated by any tool. Keep sensitive
  work in `sealed` agents (as before; approvals never closed this, since `web_fetch` was auto-approved).
- **ADR 0009, in part superseded:** the approval on each `claude_code` call is no longer a mitigation. A
  Claude-enabled agent's subscription token is protected only by being one token per agent, by `sealed`
  mode where it matters, and by revocation (how to revoke quickly is still open).
- The live `assistant` keeps its rendered `supervised` config until it is respawned; there is no
  re-render command yet (`destroy` wipes its state). Now there is: `agentctl recreate assistant` (ADR 0019).
- More weight on the guardrails that are still unverified: the smoke tests (Phase 5), `kill-all`, and
  alerts on unusual gateway or DNS activity (Phase 6).
