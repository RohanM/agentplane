# 0007: The Telegram bot token stays in the gateway, for every profile

Date: 2026-12-08 · Status: accepted. **Amended by 0024:** agents authenticate to the Telegram route with their own gateway token (`api_base_url` userinfo), and only agents with the Telegram channel may.

## Context
ZeroClaw's Telegram channel takes `api_base_url`. Telegram puts the bot token in the URL path (`/bot<token>/<method>`, `/file/bot<token>/<path>`).

Phase 0 showed:
- agentgateway can match on a dummy-token prefix and rewrite it to the real token from an env var.
- It can restrict to a method allowlist (`setWebhook`, `logOut` etc. → 403) and re-originate TLS to api.telegram.org.
- ZeroClaw doesn't validate the token format, and `strace` showed no connection bypassing `api_base_url`.
- Long polling (30s), file downloads and `/bind` pairing all worked through the gateway.

## Decision
- Agents get `bot_token = "000000:DUMMY"` and `api_base_url = "http://gateway:4100"`, in both `web` and `sealed` profiles.
- The gateway holds `TELEGRAM_BOT_TOKEN` (env) and allows only the methods ZeroClaw uses.

## Consequences
- A prompt-injected `web` agent with shell and egress can't steal the token, and can't re-point or log out the bot.
- Rotation: BotFather `/revoke`, update the env file, restart the gateway. Agents are untouched.
- A new Telegram method ZeroClaw starts using needs an allowlist entry, and fails with a 403 until it has one.
- Phase 1 still has to verify the real TLS upstream and multipart uploads (sendPhoto etc.). (The TLS
  upstream was verified 2026-12-13, architecture.md §5 item 13; multipart uploads are still untested.)
- Fallback, if this ever breaks: the token goes in the agent, for `web` profiles only.
