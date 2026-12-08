# 0007: Where the Telegram bot token lives (gateway vs agent)

Date: 2026-12-08 · Status: **proposed**, pending phase0 item 3

## Options
1. **Gateway**: the agent uses `api_base_url=http://gateway:4100` with a dummy token, and the gateway rewrites `/bot<DUMMY>/…` and `/file/bot<DUMMY>/…`. Required for `sealed`.
2. **Agent**: the agent holds the token and talks to api.telegram.org directly (`web` only). A leaked token lets someone impersonate the bot until it is revoked via BotFather.

## Decision
TBD.
