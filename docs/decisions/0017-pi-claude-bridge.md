# 0017: Claude in pi agents through pi-claude-bridge

Date: 2026-12-13 · Status: accepted 2026-12-13 (being built; nothing verified yet). Builds on 0012; amends 0009
(one shared operator credential instead of one token per agent).

## Context
We want a pi agent to use Claude, billed to the operator's subscription, within ADR 0009's rules: only
the unmodified Claude Code binary holds the subscription credential, and that credential is minted through
Anthropic's own sign-in flow.

There are two pi extensions for this (READMEs read 2026-12-13):
- **[pi-claude-bridge](https://github.com/elidickinson/pi-claude-bridge)** (npm `pi-claude-bridge`, pi ≥
  1.5.1). It runs Claude Code through Anthropic's
  [Agent SDK](https://github.com/anthropics/claude-agent-sdk-typescript), which spawns the Claude Code
  binary bundled with the SDK. pi's tools are bridged into the session. Claude Code "inherits pi's
  environment", including `ANTHROPIC_BASE_URL`. Its auth is "Claude Code's login, _not_ pi's `/login`".
  Config is in `~/.pi/agent/claude-bridge.json`. Models are `claude-bridge/<model>`.
- **[pi-claude-code](https://github.com/earendil-works/pi-claude-code)** (from pi's maintainers). It runs
  `claude -p` per turn, Claude Code "only talks to the model", and pi runs the tools. But it "rejects
  auth-token, proxy, Bedrock, Vertex, or Foundry overrides", so it can't go through our gateway. It
  opens with "The future of this extension is uncertain".

Anthropic's [terms](https://code.claude.com/docs/en/legal-and-compliance) (read 2026-12-13):
- They allow "an end user … signing in to the unmodified Claude Code binary with their own Claude
  subscription, including where a platform hosts Claude Code".
- They forbid developers to "collect, store, or intermediate Claude.ai credentials".
- Plan limits "assume ordinary, individual usage of Claude Code and the Agent SDK".

The [auth docs](https://code.claude.com/docs/en/authentication):
- `claude setup-token` runs the browser flow and prints a one-year token for `CLAUDE_CODE_OAUTH_TOKEN`.
  It saves the token nowhere.
- A `/login` login lives in `~/.claude/.credentials.json` (mode 0600) and is refreshed by Claude Code.
- The docs say nothing about copying that file to another machine.

## Decision
- **Bridge: pi-claude-bridge.** Only it can use the gateway (`ANTHROPIC_BASE_URL`), and that's what keeps
  `sealed` agents sealed and Claude usage logged and budgeted per agent (ADR 0009's verified pass-through
  route).
  - The binary it runs is Anthropic's own, unmodified, bundled with the Agent SDK. pi never handles the
    token; it only passes on its environment.
  - **Not pi-claude-code:** it would need direct egress to api.anthropic.com from the container.
- **Credential: the operator's own login, reused by every Claude-enabled agent.** No step per agent:
  spinning up 10 agents and tearing them down needs nothing from the operator.
  - This is the operator using Anthropic's first-party client on their own subscription. Nothing is
    resold, and pi never handles the token.
  - **Chosen form:** one long-lived `claude setup-token` token (one year, minted once through
    Anthropic's flow). It's stored at `secrets/claude/operator.oauth_token` and given to each
    Claude-enabled agent as `CLAUDE_CODE_OAUTH_TOKEN`.
    - It doesn't refresh, so copies can't invalidate each other or the operator's own Claude Code.
  - **Not chosen:** copy `~/.claude/.credentials.json` into each agent at spawn. That's a refreshable login
    (about 8 hours per access token). If refresh tokens rotate, the first copy to refresh logs out every
    other copy, possibly the operator's own Claude Code. Also, HOME is a tmpfs, so a refreshed copy is lost
    on restart. `TODO`: check whether refresh tokens rotate, before using this form.
  - **Trade-off accepted:** one credential for all agents. A leak from any `web` agent exposes the
    operator's subscription, and revoking it stops every agent at once. This replaces ADR 0009's one token
    per agent.
- **Image** (`images/pi`):
  - `pi-claude-bridge` and the Agent SDK are added to `package.json` and the lockfile (`npm ci
    --ignore-scripts`, sha512-checked, ADR 0012).
  - The bundled Claude Code version goes in `versions.env` (`CLAUDE_CODE_VERSION`). The build fails if
    the binary reports another version.
  - It's installed as a local pi package, never by `pi install npm:` at runtime.
- **Rendering:**
  - A `claude_code: {enabled: true}` pi profile gets a rendered, read-only `claude-bridge.json`:
    `autoMemoryEnabled: false`, `strictMcpConfig: true`, and `pathToClaudeCodeExecutable` pointing at the
    pinned binary.
  - Its container gets `ANTHROPIC_BASE_URL=http://gateway:4000`, `ANTHROPIC_CUSTOM_HEADERS` (its gateway
    token), `CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC=1` and `DISABLE_AUTOUPDATER=1`.
  - The gateway key gets `claude-*` in `allowedModels`.
  - render.py's refusal of `claude_code.enabled` is lifted for `kind: pi` only. ZeroClaw keeps it until
    its image has the binary.
- **Budgets:**
  - Claude models get list prices in `gateway/model-catalog.json`. The USD budget then caps
    API-equivalent spend per agent per day, a guard against runaway loops, though the subscription is
    what's billed.
  - Without prices, only the token backstop applies (ADR 0015: unpriced models aren't charged).
- **Not done:**
  - **`CLAUDE_CODE_ENTRYPOINT` stays unset.** The bridge suggests overriding it to avoid Agent SDK quota
    weighting. That misreports the client to Anthropic.
  - **No Claude on always-on agents by default** (ADR 0009: plan limits assume individual use).

## Consequences
- **The pi process and its tools can read the token** from the environment. In `web` mode a
  prompt-injected agent can exfiltrate it; in `sealed` mode the gateway only forwards it to Anthropic.
  Since the credential is shared, `web` + Claude is the combination to keep rare.
- Claude Code runs pi's bridged tools. The bridge says permissioning belongs "on the Pi side", and here
  the sandbox is the boundary (ADR 0011).
- **Quota:**
  - Agent SDK traffic reportedly drains the 5-hour window about 2× faster per token
    ([claude-code#97074](https://github.com/anthropics/claude-code/issues/97074)).
  - Anthropic announced, then put on hold, moving SDK and `claude -p` use to separate credit.
  - Either could change the economics without notice.
- **A community extension in the image** runs with the agent's full permissions. It's pinned by lockfile
  and needs reviewing before it's added, and again on each bump.

## To verify (each before the next step)
- The SDK's bundled binary is Anthropic's published build, and how to read its version (`--version`).
- The bridge passes `CLAUDE_CODE_OAUTH_TOKEN` and `ANTHROPIC_BASE_URL` through to the binary, and the
  binary honours both under `--read-only` with HOME on a tmpfs. To check: a mock gateway, as in ADR 0009.
- The gateway's Anthropic pass-through route works with a real `setup-token` token, from a `sealed`
  container.
- Where the bridge writes Claude Code's session files (they must land on the state volume, not the
  read-only rootfs), and the effect of `CLAUDE_CONFIG_DIR` (the bridge refuses it in its `env` object).
- How a `setup-token` token is revoked (ADR 0009's open question). Until it's known, a leaked token
  can't be shut off quickly.
