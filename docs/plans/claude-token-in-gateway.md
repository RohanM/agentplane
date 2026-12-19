# Plan: the Claude token moves out of the sandbox, into the gateway

Date: 2026-12-18 · Status: **built** 2026-12-19 off-host ([ADR 0034](../decisions/0034-claude-token-in-the-gateway.md));
order of work steps 1 and 2 done, 3 and 4 (on the host) to do. Terms decision made by the operator
2026-12-18 (step 0). Changes ADR 0009 and 0017 and the first two invariants in `CLAUDE.md`. Idea taken from
[speedshop/agent-plane](https://github.com/speedshop/agent-plane) (`spec/6_capabilities.md`, "first-party
pass-through subscription routes"), compared 2026-12-16.

## Why
Today a Claude-enabled agent gets the operator's `claude setup-token` token as `CLAUDE_CODE_OAUTH_TOKEN`
(ADR 0017). Everything in that container can read it: pi, its extensions, Claude Code's Bash tool, and any
code the agent installs. In `web` mode a prompt-injected agent can send it anywhere. It's shared by every
Claude agent, valid for a year, and we don't know how to revoke it quickly (ADR 0009, open since
2026-12-09). It's the one live credential in any sandbox, and the biggest hole in "agents hold no secrets".

If the gateway adds the token instead, the container holds only its gateway token and a placeholder:
- a leak from an agent gives away nothing that works outside the gateway
- one agent's Claude access ends when its gateway key is revoked (`destroy`, `reload`, `kill-all`)
- rotating the token means restarting the gateway, not recreating every Claude agent
- `sealed` Claude agents become an ordinary profile choice

## What was checked (2026-12-18, natively, pinned agentgateway v1.8.1, mock upstream)
- **Injection works per route, from a file.** On the `claude-*` model entry,
  `auth: {key: {value: {file: …}, location: {header: {name: authorization, prefix: "Bearer "}}}}`
  replaces the client's `Authorization` (exactly one header reaches the upstream), passes `anthropic-beta`
  and `anthropic-version` through unchanged, and keeps `requestHeaders.remove: [x-agentplane-token]`.
  `--validate-only` accepts it.
- **Only Claude-enabled keys reach it.** A key without `claude-*` in `allowedModels` gets 403 ("model …
  is not allowed for this API key"); no key, or only the placeholder, gets 401. The upstream saw nothing
  in either case.
- **The token is never logged.** Neither the real nor the placeholder value appears in the access log.
- **Rotation reloads natively** (file watch). Under `runsc` the gateway doesn't see host-side file changes
  (architecture.md Phase 0 item 11), so on the host rotation means a gateway restart. TODO: confirm on the
  host with `agentctl up gateway` after `bin/claude-token`.
- `requestHeaders.set: {authorization: "Bearer $VAR"}` (env expansion, like the Telegram token) also works,
  but `auth` with a file is better: no env var in `docker inspect` (review F10), and it's the documented
  credential field.
- **Claude Code with a fake token:** ADR 0017's native test already ran the pinned Claude Code with a fake
  `sk-ant-oat01-…` token against a mock. It sent it as `Authorization: Bearer` with the OAuth
  `anthropic-beta` value, made one request to the base URL and contacted no other host. So Claude Code
  doesn't check the token locally, and a placeholder of the right shape keeps it in subscription mode
  (which is what makes it send the OAuth beta value Anthropic requires).

## Step 0: the terms question (decided 2026-12-18)
Read 2026-12-18 at [Legal and compliance](https://code.claude.com/docs/en/legal-and-compliance)
("Authentication and credential use", "Can customers offer Claude Code in their products?"),
[LLM gateway](https://code.claude.com/docs/en/llm-gateway) ("Subscriptions and gateways") and the
[gateway compatibility guide](https://code.claude.com/docs/en/llm-gateway-protocol) ("Request headers"):

- For: "Nor does it prevent an end user from signing in to the unmodified Claude Code binary with their own
  Claude subscription, including where a platform hosts Claude Code." The gateway docs describe gateways
  that pass subscription traffic on, and say they "must forward `Authorization` and the OAuth capability in
  `anthropic-beta`". The token is still minted through Anthropic's own flow, used only by the operator, for
  the operator's own work, and nothing is resold.
- Against: "developers may not collect, store, or intermediate Claude.ai credentials or session tokens".
  Every sanctioned gateway case in the docs has **Claude Code** sending the subscription credential, and
  the gateway forwarding it. Here the gateway would **insert** it, on requests Claude Code sent with a
  placeholder. That is closer to "intermediate" than anything the docs describe, and it's the exact reason
  ADR 0009 rejected this design ("That would be storing and intermediating it").
- Also: the gateway can't prove a request came from Claude Code. An agent that holds its gateway key can
  send its own `/v1/messages` requests with `curl`, and the gateway would add the subscription credential to
  them. Today the same agent could take the token itself, so it's no worse for security, but it's the
  operator's infrastructure doing it. A `user-agent` check (below) is hygiene, not enforcement.
- speedshop/agent-plane says its version is "consistent with Anthropic's ToS". That's their claim; the
  docs don't say so.

**Finding: the docs neither allow nor forbid this clearly.** The "intermediate" sentence is addressed to
developers building products for other users, which the operator is not, but its wording is
unconditional. `TODO (operator, blocking)`: decide, preferably after asking Anthropic (the legal page
points to [sales](https://www.anthropic.com/contact-sales) for "questions about permitted authentication
methods").

**Operator decision (2026-12-18): go ahead.** The operator takes speedshop/agent-plane's published use of
the same pattern (official harness, gateway adds the subscription credential on egress) as acceptance of it
as security best practice, and accepts the remaining terms risk. Anthropic has not been asked and has not
confirmed it. If Anthropic says otherwise, revert to ADR 0017 (the change is one template entry and one
env var).

## Changes (once step 0 says yes)
1. **Gateway mount** (`lib/agentctl/gateway.sh`): mount `secrets/claude/operator.oauth_token` read-only at
   `/run/secrets/claude_oauth_token`, only when the file exists. The template's comment "never
   secrets/claude/" is reversed.
2. **Template** (`gateway/config.template.yaml`): the `claude-*` model entry gains the `auth` block above.
   When the token file is missing, render the entry without `auth` **and** with no Claude keys allowed:
   `render.py` drops `claude-*` from every key's `allowedModels` and warns, so Claude agents fail with 403
   rather than the gateway failing to start (it would, on a missing `{file:}`; TODO: confirm). Fail closed
   for Claude only.
3. **Optional hygiene:** an `authorization` rule on the Claude model entry requiring
   `request.headers["user-agent"].startsWith("claude-cli/")`. Spoofable; it documents intent and blocks
   accidental use by other clients. TODO: check that `LocalLLMModels.authorization` exists in v1.8.1 (the
   current schema lists it) and that the bridge's user agent is `claude-cli/… (external, sdk-ts, …)`, as
   ADR 0017 recorded.
4. **Agent environment** (`lib/agentctl/agents.sh`, `pi_container_args`): `CLAUDE_CODE_OAUTH_TOKEN` becomes a
   fixed placeholder, `sk-ant-oat01-agentplane-placeholder-not-a-token`, set in the image's environment
   (`images/pi/Dockerfile`), not by agentctl. `ANTHROPIC_BASE_URL`, `ANTHROPIC_CUSTOM_HEADERS`,
   `CLAUDE_CONFIG_DIR`, `DISABLE_AUTOUPDATER` and `CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC` stay.
   `claude_token()` is no longer called by `spawn`/`recreate` for the container; spawn still refuses a
   Claude profile when the token file is missing (better a clear error than a 403 later).
5. **`bin/claude-token`**: after storing, print `sudo -u agentplane agentctl up gateway` (not "recreate
   each Claude agent"). ADR 0016: a gateway restart leaves agents running; calls in flight fail.
6. **Profiles**: drop "a web agent can read it: keep such agents few" from `pi-claude.yaml`. Add a
   `pi-claude-sealed` profile if wanted (it now needs nothing special).
7. **Docs**: ADR (below); `architecture.md` §3 network-mode table ("Secrets in agent"), §7 residual risks
   (the Claude-token bullet; it still says "one token per agent", stale since ADR 0017); README intro and
   "What lives where"; `site.example/secrets.README`; ADR 0032's no-escalation table ("Claude token: none <
   holds the token" becomes "Claude route: no < yes").

### `web` vs `sealed`
- `sealed`: unchanged in reach (gateway only). The agent no longer holds anything Anthropic would accept.
- `web`: Claude Code could be pointed at `api.anthropic.com` directly (unset `ANTHROPIC_BASE_URL`), but with
  only the placeholder it gets 401. Bypassing the gateway is now harmless. What remains is that the agent
  can use the subscription **through** the gateway with any client, bounded by its budget (ADR 0015),
  `allowedModels`, and the kill switch.

### Expiry and refresh
`setup-token` tokens last a year and aren't refreshed (authentication docs). Nothing in the container
changes. Add the mint date to `bin/claude-token`'s output and a `TODO` reminder in `agentctl status`
(e.g. warn 30 days before a year is up; the date is the token file's mtime). On expiry, Anthropic returns
401 to every Claude agent at once: mint, store, `up gateway`.

### Draft `CLAUDE.md` invariants
- No real secrets in this repo or in agent images or containers. Secrets live only in
  `/etc/agentplane/secrets/` and are mounted into the gateway alone. (The exception is removed.)
- No Anthropic API key. The operator's Claude subscription token (`claude setup-token`) is added by the
  gateway only on its Anthropic pass-through route, only for the keys of agents whose profile enables
  Claude Code, whose requests come from the unmodified Claude Code binary (ADR 0034).

## Tests
- `tests/test_render.py`: with a token file, the `claude-*` entry has `auth` pointing at
  `/run/secrets/claude_oauth_token` and the token's **value** appears nowhere in the rendered config; with
  none, no key has `claude-*` and a warning is printed.
- `tests/test_gateway_validate.py`: the rendered config with `auth` passes the pinned `--validate-only`.
- New, in the same file or a sibling: start the pinned binary natively against a local echo upstream (as
  done for this plan), and check: one `Authorization` with the injected value; 403 for a non-Claude key; 401
  for no key; the value not in the access log. Fast (about 3 s); skip if the cached binary is absent, as the
  validate test does.
- `tests/test_agentctl.py`: under stubs, a Claude spawn's `docker create` has no `sk-ant-oat01-` value but
  the placeholder, and the gateway's `docker create` mounts the token file only when it exists.
- `tests/smoke.sh`: `secrets` now expects **no** real Claude token in any agent's environment or mounts (the
  "unless Claude-enabled" exception goes); `hardening` allows the new gateway mount. A new opt-in
  `claude-live` test: one `agentctl run` with a one-word prompt on a scratch `pi-claude` agent, then the
  gateway log shows a 200 on `claude-*` for that agent. Also check that nothing in the DNS log for that
  agent looks up `api.anthropic.com` or `claude.ai` (TODO: Claude Code features that bypass the base URL
  with a real token, such as account or usage lookups, fail quietly with a placeholder; list them on this
  first run).

## Order of work
0. Operator: terms decision. Done 2026-12-18 (go ahead).
1. Template, render and tests (off-host).
2. agents.sh, Dockerfile, claude-token, smoke tests.
3. On the host: `up gateway`, `recreate` each Claude agent once (to drop the real token from its
   environment), run `smoke.sh secrets claude-live`.
4. Since every running Claude agent has held the token: rotate it (`bin/claude-token`, `up gateway`) once
   step 3 passes. TODO: how to revoke the old one is still unknown (ADR 0009); minting a new one doesn't
   revoke it.

## As built (2026-12-19)
Where the build differs from the changes above, or settles their TODOs:
- **One decision, in agentctl.** `claude_token_stored` (the token file exists) decides the gateway's mount,
  `render.py gateway`'s new last argument (`yes` or `no`; render.py never reads the token) and the check
  below. With `no`, the route renders `auth: null`, no key gets `claude-*`, and render.py warns, naming the
  Claude agents (so `resume` refuses then, as for any warning).
- **A missing file:** `--validate-only` fails, and a hot reload naming it is refused while the old config
  keeps running ("Failed to reload config"; checked natively). A gateway started before the token was
  stored has no mount, so `apply_gateway_config` refuses such a reload up front with "restart it: agentctl
  up gateway" instead of timing out. This is also the state right after installing this change, until
  step 3's `up gateway`.
- **Hygiene rule built** (item 3): `LocalLLMModels.authorization` exists in v1.8.1 (unknown fields are
  refused, and this one is accepted). Rule: `"user-agent" in request.headers &&
  request.headers["user-agent"].startsWith("claude-cli/")`; another or no user agent gets 403. Claude Code
  2.1.353 (the operator's own CLI, run natively with the placeholder through the gateway) sent
  `claude-cli/2.1.353 (external, sdk-cli)`; the pinned 2.1.321 sent `claude-cli/2.1.321 (external, sdk-ts,
  agent-sdk/0.3.321)` (ADR 0017). `TODO`: confirm on the host (`claude-live`).
- **Expiry:** `agentctl status` warns when the token file is over 335 days old; `bin/claude-token` prints the
  date it stored the token.
- **Tests:** as planned, plus agentctl's invariants (no `CLAUDE_CODE_OAUTH_TOKEN` in any docker call's
  environment, the token's value in no env and not in the gateway config) and the reload refusal. The native
  test is `test_gateway_validate.ClaudeRoute`.
- **Not built:** a `pi-claude-sealed` profile (item 6, "if wanted").

## Draft ADR (0034, amends 0009 and 0017)

> # 0034: The gateway adds the Claude subscription token; agents hold a placeholder
>
> Date: … · Status: proposed. **Amends 0009** (reverses "the gateway can't inject the subscription
> token") **and 0017** (where the operator's token is held). Changes the first two `CLAUDE.md` invariants.
>
> ## Context
> Since ADR 0017, every Claude-enabled agent holds the operator's one-year `setup-token` token in its
> environment, readable by anything in the sandbox, and exfiltrable in `web` mode. It's shared by all of
> them and can't be revoked quickly. agentgateway v1.8.1 can set `Authorization` from a file on the
> `claude-*` route, for keys allowed `claude-*` only (checked 2026-12-18 against a mock). Claude Code,
> given a token-shaped placeholder, behaves as a subscription client and sends the OAuth `anthropic-beta`
> value (ADR 0017's native test). Anthropic's terms allow the unmodified Claude Code on one's own
> subscription, including when hosted, and gateways that pass subscription traffic on; they also say
> developers "may not … intermediate Claude.ai credentials". The operator decided on 2026-12-18 to
> proceed, taking speedshop/agent-plane's published use of the same pattern as acceptance of it as
> security best practice; Anthropic has not confirmed it.
>
> ## Decision
> - The token stays in `secrets/claude/operator.oauth_token`, minted by `bin/claude-token`, and is mounted
>   into the gateway only. The gateway sets it as `Authorization: Bearer` on the `claude-*` route, which
>   only keys of Claude-enabled agents may use.
> - Agents get `CLAUDE_CODE_OAUTH_TOKEN=sk-ant-oat01-agentplane-placeholder-not-a-token` from the image.
>   Everything else of ADR 0017 stays: the unmodified pinned binary, the bridge, the base URL, the gateway
>   token in `ANTHROPIC_CUSTOM_HEADERS`, nonessential traffic off.
> - Without the token file the gateway starts with no key allowed `claude-*`.
> - Rotation: `bin/claude-token`, then `agentctl up gateway`. No agent is recreated.
>
> ## Consequences
> - No live credential is in any sandbox. A Claude agent's access ends with its gateway key.
> - Any client holding a Claude-enabled agent's gateway key can use the subscription through the gateway,
>   within that agent's budget. Accepted: the same agent could take the token itself before this.
> - The gateway now holds every secret. Its compromise exposes the subscription too.
> - A gateway restart is needed to rotate the token under `runsc`.
> - Claude Code features that call Anthropic outside the base URL with the token fail with the
>   placeholder (none seen so far; list them on the first live run).
> - `sealed` Claude agents need nothing special.
