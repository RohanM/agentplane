# 0039: Tendril as a second MCP target on the gateway

Date: 2026-12-20 · Status: accepted. No invariant in `CLAUDE.md` changes.

## Context
Tendril is an agent orchestrator built on trellis, in its own repo: a Rust host service with SQLite and a
web UI. A **gardener** is a trellis agent that holds a long-running goal; Tendril wakes it on events, and it
splits the goal into tasks. A **sprout** is an agent that does one task and is then destroyed. Tendril
decides what agents work on; trellis runs them and enforces grants (the boundary of ADR 0028 and 0032).
Agents call Tendril's tools to create tasks, post comments and update a goal's journal. The operator wants
those tools in trellis's MCP server, not on a new route.

Measured 2026-12-20 with the pinned agentgateway (v1.8.1), two MCP targets on one listener:
- In the default `prefixMode` (`conditional`), one target keeps its tools' names and two prefix them:
  `spawn` becomes `broker_spawn`, and a call to `spawn` fails (HTTP 500). The names would depend on
  whether a site has Tendril.
- In the default `failureMode` (`failClosed`), a target that refuses connections fails every client's
  `initialize`: agents would lose the broker whenever Tendril is down. This is upstream's #138.
- With `failureMode: failOpen`, such a target is left out: `initialize` and `tools/list` answer at once
  with the broker's tools, which work. A target that accepts and never answers is left out after its own
  `requestTimeout` (agentgateway#4652, open). The timeout is per target.

## Decision
- The `:3000` listener sets `failureMode: failOpen` and `prefixMode: always`. Every tool is named
  `<target>_<tool>` on every site: the broker's are `broker_spawn`, `broker_result`, … (pi:
  `mcp__trellis__broker_spawn`). The orchestrate skill and its `wait-job` use those names.
- `render.py mcp_targets` renders the targets. The broker always (port 3100, 900 s). Tendril only when the
  site sets `TENDRIL_USER` (its system user, which Tendril's own install creates): the same `tr-mcp`
  address, port 3101, the same transformation (the gateway sets `x-trellis-agent` from the key and
  replaces any value the client sent), and a 10 s timeout, so a stalled Tendril delays connecting by 10 s
  at most. Tendril's tools must therefore answer within 10 s.
- A new grant, `grants.tendril: true`, decides which agents see Tendril's tools. Each such agent gets the
  allow rule `apiKey.user == "<name>" && mcp.tool.target == "tendril"`, and pi's `mcp.json` lists the
  server for it. It is a power dimension (`false < true`), so the no-escalation rule covers it.
  This replaces the handover's single rule for every agent: trellis, not Tendril, decides who may reach it.
- The firewall guards port 3101 as it does 3100 (from `br-tr-mcp` alone), whether or not the site has
  Tendril: closed by default, with no site key to forget.

## Consequences
- With `TENDRIL_USER` unset, the rendered config differs from before only in the two listener settings
  and the broker's tool names.
- A call to a tool whose target is down fails with HTTP 500 rather than a tool error. Agents only call
  tools they were listed, so this needs a target to die mid-session.
- Tendril trusts `x-trellis-agent` alone, as the broker does, so nothing but the gateway may be attached
  to `tr-mcp` (already the broker's rule).
- `TODO`: revisit the 10 s timeout when agentgateway gives discovery its own timeout (agentgateway#4572,
  open); `mcp.tool.name` rules (the template's `TODO`) see the prefixed names, untested.
- `TODO`: on the host, after `TENDRIL_USER` is set and Tendril listens on 3101: `tools/list` from a pi agent
  with `grants.tendril` shows both targets' tools.
