# 0004: Network mode is chosen per profile: `web` (guarded egress) or `sealed` (none)

Date: 2026-12-08 · Status: accepted

## Context
ZeroClaw's built-in `web_fetch`, `web_search_tool` and `http_request` connect directly and deliberately ignore proxy settings. A fully sealed network means replacing them with gateway-fronted MCP tools, and the shell can't `git clone` or `pip install`. Unless fetch is domain-allowlisted, sealing doesn't prevent exfiltration anyway. What it really buys: protection for the LAN and host, full audit, and no arbitrary downloads.

## Decision
- `web`: bridge network with internet egress. A firewall (`DOCKER-USER`/`INPUT`) drops traffic to RFC1918, link-local/metadata, CGNAT, the host, multicast and IPv6 ULA/link-local; the gateway and resolver are allowed. DNS goes through a logging resolver. Built-in tools work as they are.
- `sealed`: `--internal` network; only the gateway is reachable. Network built-ins are disabled; fetch/search come via MCP backends behind the gateway.
- In both modes, LLM traffic and credentialed services go through the gateway.

## Consequences
- The first assistant uses `web`. Sensitive work goes in `sealed` agents.
- In `web` mode the firewall is the LAN boundary, so it must survive Docker restarts and be smoke-tested.
- ZeroClaw's `allow_private_hosts=false` is not relied on, because the shell bypasses it.
