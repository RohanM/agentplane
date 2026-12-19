# 0008: agentctl renders all configs; secrets load from files/env in the gateway only

Date: 2026-12-08 · Status: accepted. **Amended by 0009:** an agent with Claude Code enabled also gets `CLAUDE_CODE_OAUTH_TOKEN` in its container environment, from `/etc/agentplane/secrets/claude/<agent>.oauth_token` (**0017:** one shared `claude/operator.oauth_token`). **Amended by 0034:** no longer; the token is mounted into the gateway only, and agents get a placeholder from the pi image. **Corrected by 0027:** there is no env-file; the Telegram token and `SESSION_KEY` reach `docker create` through agentctl's environment (ADR 0010), and Docker keeps them in the container's config.

## Context
- ZeroClaw does **not** expand `${VAR}` in `api_key` or MCP headers (it sends the literal string → 401). It does read `ZEROCLAW_providers__models__<type>__<alias>__api_key` env overrides.
- agentgateway reads secrets from files (`apiKey: {file: …}`, `backendAuth: {key: {value: {file: …}}}`; file changes hot-reload) or from `$VAR` env expansion (anywhere in the config, including route paths; needs a restart).
- If `SESSION_KEY` is unset, agentgateway rewrites its own config file to append a session key.

## Decision
- `agentctl` renders per-agent ZeroClaw configs from `profiles/templates/*.config.toml`. The only credential an agent's config holds is its own gateway token.
- The gateway config is rendered from `gateway/config.template.yaml`, with no secrets inline:
  - provider and MCP backend keys come from files in `/etc/agentplane/secrets`, mounted read-only into the gateway only
  - the Telegram token and `SESSION_KEY` come from a root-only env-file
- The rendered gateway config lives on a writable path (`/var/lib/agentplane/gateway/`).
- Budgets need `config.database` (SQLite at `/var/lib/agentplane/gateway/gateway.db`).

## Consequences
- Agent tokens appear in the rendered gateway config. Later, switch to `keyHash: sha256:…` (documented, untested).
- Only one agentgateway instance per host: its readiness port 15021 is fixed. It listens on all interfaces, so publish no host ports.
