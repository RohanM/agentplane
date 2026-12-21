# 0003: agentgateway is the single credential gateway (LLM + MCP)

Date: 2026-12-08 · Status: accepted. **Amended by 0009:** there is no Anthropic API key; the Anthropic route passes the Claude Code subscription token through untouched (**0017:** one token, the operator's, shared by every Claude-enabled agent), so gateway budgets don't cover Claude. **Amended by 0034:** the gateway adds that token on the `claude-*` route itself; agents send a placeholder. **Amended by 0015:** budgets are in USD from our own price catalog, with a token backstop; the `rolling` windows are fixed 24h periods from midnight UTC.

## Context
Agents must hold no provider or service secrets. Candidates: LiteLLM (best spend tracking, but Python ~400 MB plus Postgres; malicious PyPI releases 1.82.7/1.82.8 in March 2026), Caddy/nginx header injection (no token stats), agentgateway (Rust, LLM + MCP), Bifrost, Docker MCP Gateway (depends on Docker Desktop secrets).

## Decision
Use agentgateway v1.8.1 for both LLM and MCP. The spike verified:
- dummy keys are stripped and the real key injected (OpenAI and Anthropic styles)
- per-request JSON logs include token usage; Prometheus token metrics are exposed
- MCP bearer auth works, with a CEL tool allowlist, upstream credential injection and per-call logs
- RSS is ~35–46 MB

## Consequences
- The gateway holds every secret. Keep it pinned, publish no host ports, keep its config minimal.
- Per-key hard budgets work natively (Phase 0): `budgets: [{limit: {unit: Tokens|USD}, window: {rolling: 24h}, onBudgetExceeded: Block}]` returns 429, with usage persisted in SQLite. Caveats: charged after the response (one call can overshoot), windows are UTC-aligned, USD caps need a cost catalog. **LiteLLM is not needed.**
- Per-agent identity: strict API keys with `metadata.user`, which appears in access logs; `config.metrics.fields.add: {agent: 'apiKey.user'}` gives per-agent token metrics; `allowedModels` per key.
- ZeroClaw's Anthropic provider sends `x-api-key`, so the key `location` must be a CEL expression that accepts both `x-api-key` and `Authorization: Bearer`.
- Anthropic `baseUrl` must end in `/v1`. Logging of tool arguments is a startup-only setting.
