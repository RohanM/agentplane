# 0029: `agentctl notify`: a message to the operator, through the gateway

Date: 2026-12-14 · Status: accepted (built and tested off the host; not yet run on the host). Step 7 of the
[self-hosting MVP](../plans/self-hosting-mvp.md). Adds to 0007 and 0024 (a second, separate use of the bot).

## Context
The orchestrator now merges reviewed work without waiting for the operator (ADR 0030), so the operator needs
to hear about each outcome. The operator chose a Telegram message (quiz answer A2b) through a new, generic
`agentctl notify`, with the bot token staying in the gateway.

What exists:
- The bot token is only in the gateway (ADR 0007): `$TELEGRAM_BOT_TOKEN` in its environment, put into the
  upstream path by a route. agentctl passes it to `docker create` by name, but never uses it itself.
- The Telegram listener (`:4100`) takes only ZeroClaw agents' keys (ADR 0024), and at most one Telegram agent
  exists (ADR 0024, A1). It serves the agent's own polling and replies; it allows `sendMessage` to any chat.
- The gateway publishes no host ports (ADR 0008). The gateway image has `curl` and `sh` (for `agentctl ps`,
  ADR 0014). The firewall lets agents reach only 3000, 4000 and 4100 on the gateway; with `enable_icc=false`,
  Docker drops everything else between containers on a bridge (`host/firewall/web-firewall.sh`).
- agentplane must not know about issues or tasks (the boundary, ADR 0028 on its branch).

## Decision
- **`agentctl notify < message`**: generic text on stdin, at most 2000 bytes of UTF-8, sent as a plain-text
  Telegram message to the site's `TELEGRAM_USER_ID` (a private chat's id is the user's id). No arguments,
  so nothing free-form reaches a command line. It knows nothing about tasks.
  - `render.py notify-body` builds the JSON body: it removes control characters (C0 except newline and tab,
    DEL, C1), trims, and refuses an empty, oversized or non-UTF-8 message. No `parse_mode` is ever sent, so
    Telegram shows the text as is: no markup, links or buttons from the message.
  - Refused while the kill switch is set (ADR 0023); the gateway is down and deny-all then anyway.
- **A separate gateway listener, `notify` on `:4101`**, not the Telegram one, so agent keys and agentctl's
  key never share a policy:
  - API key policy, strict, header `x-agentplane-notify`. Its only key is **agentctl's notify key**, 64 hex
    characters generated once into `/var/lib/agentplane/gateway/notify_key` (mode 0600, like the session
    key) the first time the gateway config is rendered. It's in the rendered config, as every agent's
    token is (ADR 0008); no agent config holds it and no container mounts the file.
  - One route, `POST /sendMessage` (exact). Its authorization rule checks the whole request, because
    Telegram also reads parameters from the query string: no query string; `content-type:
    application/json`; a JSON object with exactly `chat_id` (the site's id, as a number) and `text` (a string
    of 1 to 4096 characters). The path is rewritten to `/bot$TELEGRAM_BOT_TOKEN/sendMessage`, upstream
    api.telegram.org over TLS, as the Telegram routes do.
  - Rendered by `render.py gateway` from `@NOTIFY_KEYS@` and `@NOTIFY_CHAT_ID@`; it now takes the key file
    and the id as arguments. The deny-all config (ADR 0023) has no such listener.
- **agentctl sends it from inside the gateway's container**: `docker exec -i ap-gateway sh -c '<fixed
  script>'`, which reads the key as the first line of stdin and posts the rest to `http://127.0.0.1:4101`.
  The key and the message never appear on the host's command lines; inside the gateway's sandbox only the
  gateway sees curl's arguments, and it holds the key anyway. agentctl never reads the bot token for this.

Alternatives:
- The existing `:4100` route with agentctl's key added: one policy for two kinds of caller, and that route
  allows any chat and many methods. Rejected.
- agentctl calls api.telegram.org itself: it would read the bot token, which only the gateway uses (ADR 0007).
- A pi or ZeroClaw agent sends it: agents would then hold a way to message the operator. Rejected.

## Consequences
- Who can send: whoever can run `agentctl` (the operator through sudo, and the agentplane user), only to the
  operator's chat, only plain text. That user could already read the bot token; this gives no one more.
- Agents can't use it: the listener isn't reachable from the agent networks (firewall: `ap-web` agents may
  reach only 3000, 4000 and 4100 on the gateway and nothing else in 172.16/12; `ap-sealed` agents only
  those three ports), and they don't have the key. A bug that let one reach `:4101` would still need the
  key. The gateway is also on `ap-mcp` and `ap-egress`, where no agent runs.
- The bot is shared with the `assistant` agent: notifications arrive in the same chat as its replies,
  from the same bot. Sending doesn't consume updates, so it doesn't disturb `getUpdates` polling.
- **Verified 2026-12-14**, natively with the pinned agentgateway v1.8.1 and a mock Telegram
  (`tests/test_gateway_validate.py`, `NotifyRoute`, which runs the rendered listener and route): the
  message arrives with the real token in the path and without the key header; no key or an agent's token:
  401; another chat id, a string id, an extra field (`parse_mode`, `reply_markup`), an empty or 4097-
  character text, a query string (also one ending in `/sendMessage`), a form body or non-JSON: 403, and
  nothing reaches the upstream. agentctl under stubs (`test_agentctl.Notify`): the fixed docker call, no
  secret in any argv, the key kept across reloads, refusals, the kill switch.
- `tests/run.sh` binds two free local ports for `NotifyRoute` (the listener and the mock) and moves the
  gateway's admin, readiness and stats ports to free ones too.

## Not yet run on the host
`TODO` (verifies the real Telegram API, runsc and the firewall):
- Deploy: `sudo ./install.sh`, then `sudo -u agentplane agentctl reload` (or `up gateway`). Check that a hot
  reload opens the new listener under runsc: `echo 'agentplane: test' | sudo -u agentplane agentctl notify`
  prints "notified" and the message arrives in your chat. If the reload doesn't open it, `agentctl up
  gateway` will (and record that here).
- `agentctl logs gateway` shows the request with `agentgateway.user="agentctl-notify"`, and no token.
- From an agent (`agentctl run` in a pi agent, or `docker exec` as root): `curl -m 5 http://gateway:4101/`
  fails to connect (the firewall), with or without a key.
- Telegram accepts the JSON body as sent (numeric `chat_id`, no `parse_mode`) and shows the text unchanged.
- `ls -l /var/lib/agentplane/gateway/notify_key` is mode 0600, owner agentplane.

## Amended on merge (2026-12-14)
Built on the layout before ADR 0028, and merged after it: `bin/orchestrate` and `bin/tasks` are now
`orchestration/bin/orchestrate` and `orchestration/bin/tasks`, the state is read with `agentctl status
--json`, and the reviewer's prompt is a project template (`orchestration/review-prompt.md`, config key
`review_prompt`).

**The reviewer runs the implementer's code.** Running the checks executes what the implementer wrote, in a
`web` container that holds the Claude token. So the sealed-reviewer question is about that code as well as
about prompt injection; and anything it does to `task/<id>` after the review would be merged with the
approval. Accepted with the rest of this ADR's risk until the operator tightens it.

