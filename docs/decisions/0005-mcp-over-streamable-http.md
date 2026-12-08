# 0005: ZeroClaw connects to the gateway over MCP `transport = "http"`

Date: 2026-12-08 · Status: accepted

## Context
In the spike with ZeroClaw v0.9.0 and agentgateway v1.8.1, `http` worked against the gateway's Streamable HTTP `/mcp` endpoint: list and call both worked, and ZeroClaw handled the SSE-framed responses. `sse` failed (405 on `/sse`, 400 on `/mcp`).

## Decision
Use `transport = "http"`, `url = "http://gateway:3000/mcp"`, with a per-agent `Authorization: Bearer` header.

## Consequences
Re-test after upgrading either component. MCP servers are granted to agents only via `mcp_bundles`.
