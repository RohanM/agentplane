# 0034: The gateway adds the Claude subscription token; agents hold a placeholder

Date: 2026-12-19 · Status: accepted (operator, 2026-12-18), built off-host; not yet run on the host.
**Amends 0009** (reverses "the gateway can't inject the subscription token") **and 0017** (where the
operator's token is held). Changes the first two `CLAUDE.md` invariants. Step 0 of ADR 0032's "Decisions
for implementation". The plan, with the terms reading and the native checks: `docs/plans/claude-token-in-gateway.md`.

## Context
Since ADR 0017, every Claude-enabled agent holds the operator's one-year `setup-token` token in its
environment, readable by anything in the sandbox, and exfiltrable in `web` mode. It's shared by all of
them and can't be revoked quickly (ADR 0009's open question). Once agents spawn agents (ADR 0032), each
Claude-enabled child would hold it too.

agentgateway v1.8.1 can set `Authorization` from a file on the `claude-*` route, for keys allowed
`claude-*` only (checked 2026-12-18 and again 2026-12-19 against a mock). Claude Code, given a token-shaped
placeholder, behaves as a subscription client and sends the OAuth `anthropic-beta` value (ADR 0017's native
test; and on 2026-12-19 Claude Code 2.1.353 through the gateway: one request, the placeholder replaced, no
other egress). Anthropic's terms allow the unmodified Claude Code on one's own subscription, including when
hosted, and gateways that pass subscription traffic on; they also say developers "may not … intermediate
Claude.ai credentials". The operator decided on 2026-12-18 to proceed, taking speedshop/agent-plane's
published use of the same pattern as acceptance of it as security best practice; Anthropic has not
confirmed it.

## Decision
- The token stays in `secrets/claude/operator.oauth_token`, minted by `bin/claude-token`, and is mounted
  into the gateway only (read-only, `/run/secrets/claude_oauth_token`). The gateway sets it as
  `Authorization: Bearer` on the `claude-*` route, which only keys of Claude-enabled agents may use.
- Agents get `CLAUDE_CODE_OAUTH_TOKEN=sk-ant-oat01-agentplane-placeholder-not-a-token` from the pi image.
  Everything else of ADR 0017 stays: the unmodified pinned binary, the bridge, the base URL, the gateway
  token in `ANTHROPIC_CUSTOM_HEADERS`, nonessential traffic off.
- The `claude-*` route also requires a `claude-cli/` user agent. It's spoofable: it marks the intent and
  stops other clients by accident (403), and enforces nothing.
- Without the token file the gateway starts with no key allowed `claude-*` and no auth on the route
  (`render.py gateway … no`; it would refuse a missing file), and `render.py` warns, naming the Claude
  agents. Spawn and recreate still refuse a Claude profile while the token is missing.
- Rotation: `bin/claude-token`, then `agentctl up gateway`. No agent is recreated. The gateway's mount is
  made when its container is created, so a token stored later isn't in a running gateway: a hot reload that
  would name it is refused with that remedy (agentgateway would refuse it too, keeping the old config).
- `agentctl status` warns once the token file is over 335 days old (a setup-token lasts a year).

## Consequences
- No live credential is in any sandbox. A Claude agent's access ends with its gateway key (`destroy`,
  `reload`, `kill-all`). Spawning a Claude-enabled agent hands out no secret.
- Any client holding a Claude-enabled agent's gateway key can use the subscription through the gateway
  (with a `claude-cli/` user agent), within that agent's budget. Accepted: the same agent could take the
  token itself before this.
- Bypassing the gateway is now harmless: Claude Code pointed at `api.anthropic.com` directly has only the
  placeholder (401). `sealed` Claude agents need nothing special.
- The gateway now holds every secret. Its compromise exposes the subscription too.
- A gateway restart is needed to rotate the token (the file is bind-mounted, and under `runsc` the gateway
  doesn't see host-side changes anyway). Calls in flight fail (ADR 0016).
- Claude Code features that call Anthropic outside the base URL with the token fail with the placeholder
  (none seen in the native runs; list them on the first live run, `tests/smoke.sh claude-live`).
- Every running Claude agent has held the real token. Once this runs on the host, rotate it; how to revoke
  the old one is still unknown (ADR 0009).
- If Anthropic says this isn't allowed, revert to ADR 0017: the template's `auth` line and the image's
  placeholder, with agentctl passing the token again.

## To verify on the host
- `agentctl up gateway`, then `recreate` each Claude agent once; `sudo tests/smoke.sh hardening secrets` and
  `sudo tests/smoke.sh claude-live` pass (the gateway's mount under `runsc`, the real Claude Code through the
  route against api.anthropic.com, the bridge's user agent `claude-cli/… (external, sdk-ts, …)`).
- Then rotate the token (`bin/claude-token`, `agentctl up gateway`).
