# 0009: Claude comes from the operator's subscription via Claude Code; no Anthropic API key

Date: 2026-12-09 · Status: accepted. Amends 0003 and 0008, and the
"no secrets in agent containers" invariant.
**Amended by 0017:** one operator token, shared by every Claude-enabled agent, replaces one token per agent.
**Amended by 0034:** the gateway does add the subscription token, on the `claude-*` route; agents hold only a
placeholder, so no agent container holds a live credential (operator's decision on the terms, 2026-12-18).
**Amended 2026-12-18** (maintenance plan item 6): ZeroClaw's `[claude_code]` tool path is deleted from the
templates and render.py. It never ran: render.py refuses `claude_code.enabled` for ZeroClaw, whose image has
no Claude Code. Claude runs only in pi agents (0017).

## Context
We want Claude inference billed to the operator's Claude subscription, not per-token API billing.
Anthropic's terms ([Claude Code legal and compliance](https://code.claude.com/docs/en/legal-and-compliance),
"Authentication and credential use", read 2026-12-08):
- Subscription OAuth is "designed to support ordinary use of Claude Code and other native Anthropic
  applications". Other products should use API keys.
- Developers "may not collect, store, or intermediate Claude.ai credentials or session tokens".
- Signing in to the **unmodified Claude Code binary** with your own subscription is allowed, including
  where a platform hosts Claude Code in sandboxes.
- Plan limits "assume ordinary, individual usage of Claude Code and the Agent SDK".

So:
- ZeroClaw's own `anthropic` provider must not use a subscription token. ZeroClaw's docs offer this
  (`claude setup-token` into `api_key`), but it puts the credential in a non-Anthropic product.
- The gateway can't inject the subscription token the way it injects API keys (ADR 0003). That would be
  storing and intermediating it.
- Wherever Claude Code runs, its own Bash tool can read the token from its environment. No container
  layout keeps the token from the agent that uses it.
- Claude Code's gateway docs do allow a gateway to **pass subscription traffic through**, if it forwards
  `Authorization` and the OAuth `anthropic-beta` value unchanged
  ([LLM gateway](https://code.claude.com/docs/en/llm-gateway)).

## Decision
- **No Anthropic API key anywhere.** The gateway's Anthropic route stops injecting credentials.
- **Claude runs only as the unmodified Claude Code binary**, signed in with a `claude setup-token` token
  that the operator mints through Anthropic's own browser flow.
- **One token per agent**, stored at `/etc/agentplane/secrets/claude/<agent>.oauth_token`. It's given to
  that agent's container only, as `CLAUDE_CODE_OAUTH_TOKEN`, and to no other container.
- **Two agent kinds:**
  - **ZeroClaw agents** use OpenCode Go as their main model, through the gateway with a per-agent gateway
    token as before. They reach Claude only through ZeroClaw's `[claude_code]` tool (`claude -p`), which
    requires approval on every call (below; dropped by ADR 0011).
  - **Claude Code agents** run Claude Code alone in a container. Image, profile and channel to be
    designed.
- **Claude Code talks to Anthropic through the gateway**, as a pass-through:
  `ANTHROPIC_BASE_URL=http://gateway:4000`, with the subscription token forwarded untouched. A separate
  per-agent gateway token goes in a custom header (`ANTHROPIC_CUSTOM_HEADERS`) for identity, logging and
  access control. Claude Code's non-essential traffic is turned off
  (`CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC=1`, `DISABLE_AUTOUPDATER=1`).

## Consequences
- **The invariant bends:** an agent that can run Claude Code holds a live credential. In `web` mode a
  prompt-injected agent can exfiltrate it. In `sealed` mode the only route out is the gateway, which
  forwards only to api.anthropic.com. Mitigations:
  - one token per agent, so a leak exposes one token
  - ~~every `claude_code` call needs approval in ZeroClaw (`always_ask`)~~ dropped: agents run fully
    autonomous (ADR 0011)
  - the token goes only to agents whose profile enables Claude Code
- **Claude Code's tools bypass ZeroClaw's policy.** `claude -p` runs its own Bash, Edit and Write,
  outside ZeroClaw's command allowlist and approvals. ~~The approval on the `claude_code` call is the
  control point~~ (ADR 0011: no approvals; the sandbox is the boundary); `allowed_tools` narrows what
  Claude Code may do.
- **Gateway budgets no longer cover Claude.** Claude usage is bounded by the subscription's plan limits,
  not by agentgateway budgets. Per-agent token logging should still work from the pass-through responses.
  OpenCode Go traffic keeps its gateway budgets.
- **Usage limits are a real risk.** Several always-on agents on one subscription is the pattern least
  like "ordinary, individual usage". It could hit plan limits or draw enforcement. Keep the number of
  Claude-enabled agents small.
- **New secrets layout:** `/etc/agentplane/secrets/claude/` is read by `agentctl` (as `agentplane`) when
  starting an agent. The token is passed into the container's environment and is never written to the
  agent's workspace or state. It's excluded from backups, like the other secrets.
- **The main model now depends on OpenCode Go.** Its terms allow this use (approved 2026-12-13: [Go
  docs](https://opencode.ai/docs/console/go/) name always-on assistants such as OpenClaw and Hermes; architecture Phase 0 item 4).

## To verify (Phase 1/2)
- ~~agentgateway forwards `Authorization` and `anthropic-beta` unchanged on a route with no provider key,
  while its API-key policy reads the gateway token from a custom header.~~ **Verified 2026-12-09** against
  a mock and an HTTPS echo service, with `passthrough: detect` and `requestHeaders.remove:
  [x-agentplane-token]`: both headers forwarded as sent, the agent token stripped, no key added, `Host` set
  to the upstream, and per-agent token usage still logged (so gateway budgets can cover Claude after all).
  Per-agent `allowedModels: ["claude-*", ...]` keeps Claude off agents that don't have it enabled (403).
- Claude Code with `CLAUDE_CODE_OAUTH_TOKEN` + `ANTHROPIC_BASE_URL` + `ANTHROPIC_CUSTOM_HEADERS` works
  through that route, from a `sealed` container with no other egress.
- ZeroClaw's `claude_code` tool passes exactly the variables in `env_passthrough` and nothing else.
- How a `setup-token` token is revoked. The docs don't say; until this is known, a leaked token can't
  be shut off quickly.
- Pin Claude Code's version and checksum in `versions.env`, and install it in the images without
  auto-update.
