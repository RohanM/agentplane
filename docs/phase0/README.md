# Phase 0 verification artifacts (2026-12-08/09)

The configs and scripts used for Phase 0 (docs/architecture.md §5): agentgateway configs for budgets,
rate limits, Telegram (plain and TLS) and MCP; early ZeroClaw profile configs; the firewall and resolver
drafts; and the mock LLM and Telegram servers the tests ran against. The results are in the Phase 0
table in docs/architecture.md; these files are the record of how they were obtained.

Kept as historical record, not maintained: the live versions are gateway/, profiles/, host/ and
resolver/. Every key and token here is a fake (e.g. `AGENT-B-KEY-inline`, `123456:REAL-FAKE-TOKEN`).
Paths under `$SPIKE` point at the original scratch area, which is not part of this repo; it also held a
throwaway CA and mock keys (not copied here), logs and the pinned binaries.
