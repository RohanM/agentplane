# 0003: agentgateway is the single credential gateway (LLM + MCP)

Date: 2026-12-08 · Status: accepted (budget enforcement pending phase0)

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
- If per-key hard budgets are not possible in agentgateway (phase0 item 1), add LiteLLM for the LLM route only.
- Anthropic `baseUrl` must end in `/v1`. Logging of tool arguments is a startup-only setting.
