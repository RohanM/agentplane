# 0017: Claude in pi agents through pi-claude-bridge

Date: 2026-12-13 · Status: accepted. Builds on 0012; amends 0009
(one shared operator credential instead of one token per agent).
**Amended by 0034:** the operator's token is mounted into the gateway, which sets it on the `claude-*` route;
Claude-enabled agents get a placeholder `CLAUDE_CODE_OAUTH_TOKEN` from the pi image, and a new token needs
`agentctl up gateway`, not `recreate`. Where this ADR says an agent holds or reads the token, read 0034.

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

## As built (2026-12-13, not yet run on the host)
- **Packages:**
  - `images/pi/package.json` adds `pi-claude-bridge` 0.13.3. It depends on `@anthropic-ai/claude-agent-sdk`
    0.3.321, whose `-linux-x64` package holds Claude Code 2.1.321.
  - The lockfile pins all of it by sha512. The image build also checks the binary's sha256 and
    `--version` against `versions.env`. The image grows by about 330 MiB.
  - The bridge's source was skimmed (its child-environment code). It passes its environment through to
    Claude Code and sets `CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC=1` itself.
- **Profile:**
  - `profiles/pi-claude.yaml`: `web`, 2 GiB, `claude_code: {enabled: true, model: claude-opus-5-5}`.
  - Budget: $300 and 500M tokens a day. The gateway's built-in catalog has Claude prices, so the USD
    budget presumably charges Claude at list price.
  - `render.py` allows `claude_code` only for `kind: pi`, and only with a `claude-*` model. The gateway key
    gets `claude-*` in `allowedModels`.
- **`agentctl`:**
  - `spawn` refuses a Claude profile without a well-formed `secrets/claude/operator.oauth_token`. It
    checks offline that the bridge lists the model.
  - The container gets `CLAUDE_CODE_OAUTH_TOKEN` and `ANTHROPIC_CUSTOM_HEADERS` (`x-agentplane-token: <its
    gateway token>`) by name from agentctl's environment, plus `ANTHROPIC_BASE_URL=http://gateway:4000`,
    `CLAUDE_CONFIG_DIR=/home/pi/.pi/agent/claude` (state volume), `DISABLE_AUTOUPDATER=1` and
    `AGENTPLANE_CLAUDE_MODEL`.
  - `agentplane-pi` then loads the bridge with `-e` and starts on `claude-bridge/<model>`.
- **`bin/claude-token`** (run by the human, as themselves): runs `claude setup-token` under `script(1)`,
  picks the token out of its output (or asks for a paste), checks its shape, and writes it with
  `sudo tee` (never in a command line). `--stdin` stores a token minted elsewhere.
  - Agents get the token when their container is created, so running agents keep the old one until
    `agentctl recreate <agent>`, which rebuilds the container and keeps its state (ADR 0019).
- **Not done:** no `claude-bridge.json` is rendered; the bridge's defaults are what we want
  (`strictMcpConfig`, no auto-memory, the bundled binary). No `sealed` Claude profile yet.

## To verify (each before the next step)
- ~~The SDK's bundled binary is Anthropic's published build, and its version.~~ **Yes:** it's in
  Anthropic's npm scope (`@anthropic-ai/claude-agent-sdk-linux-x64`). `claude --version` prints
  `2.1.321 (Claude Code)`, and the user agent says `claude-cli/2.1.321 (external, sdk-ts, agent-sdk/0.3.321)`.
- ~~The bridge passes the token and `ANTHROPIC_BASE_URL` through, and where session files land.~~
  **Yes**, tested natively 2026-12-13 with pi 1.10.0 and the bridge against a mock Anthropic endpoint,
  with `HTTPS_PROXY` pointing at the mock to catch any other egress:
  - It made one request, `POST /v1/messages?beta=true` to the base URL, and pi printed the mock's reply.
  - The fake token arrived as `Authorization: Bearer`, with the OAuth `anthropic-beta`, and
    `x-agentplane-token` came from `ANTHROPIC_CUSTOM_HEADERS`.
  - It tried no other host (no `CONNECT`).
  - pi's tools reached Claude as `mcp__custom-tools__*`.
  - Every file was written under `PI_CODING_AGENT_DIR`: Claude Code's under `claude/` (`CLAUDE_CONFIG_DIR`),
    the bridge's under `claude-bridge/`. Nothing went to HOME.
- **Still open:** the same under gVisor with the read-only rootfs (`agentctl spawn pi-claude …`).
- **Still open:** the gateway's pass-through route with a real token, then a `run`.
- **Still open:** the cost the gateway logs for a Claude call (`agw.ai.usage.cost.total`), to confirm the
  budget charges Claude.
- How a `setup-token` token is revoked (ADR 0009's open question). Until it's known, a leaked token
  can't be shut off quickly.
