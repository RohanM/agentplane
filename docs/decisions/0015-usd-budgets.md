# 0015: Budgets in dollars, with a token backstop

Date: 2026-12-13 · Status: accepted (live 2026-12-13)

## Context
Each agent had one budget: `tokens_per_day`, 2M for `web` profiles and 1M for `sealed`. The first long
`agentctl run`, a repo review by a pi agent on 2026-12-13, hit it after 32 calls and died with a 429.
- **Cache reads count in full.** The 429s started exactly where input + output passed 2M. 94% of those
  tokens were cache reads.
- **What it cost:** about $0.043. That's 1% of Go's average daily allowance for Flash.
- **Long runs cost roughly the square of their length.** Each call resends the whole conversation.
- **Token counts are a poor proxy for cost.** OpenCode Go prices Flash at $0.15 per 1M input tokens,
  $0.003 per 1M cache reads and $0.60 per 1M output tokens, so 2M tokens cost anywhere from $0.04 to
  $1.20 depending on the mix.
- **Go's own limits are in dollars**, from one pool shared by all models: $100/month at list price for
  Flash, 20% per 5h and 50% per week (`docs/models.md`). It has no daily limit.

Budgets are meant to stop extreme behaviour, not to ration ordinary work.

## Decision
- **Two budgets on every agent's gateway key**, both from the profile:
  - `budget.usd_per_day` becomes `usd-24h`: `{unit: USD}`, Block. This is the real guard.
  - `budget.tokens_per_day` becomes `tokens-24h`: `{unit: Tokens}`, Block. It's a backstop, set high, in
    case pricing fails.
- **Defaults, all four profiles:** $5/day, which is a third of Go's 5h cap and a tenth of its weekly cap,
  and 200M tokens/day.
- **Prices are ours,** in `gateway/model-catalog.json`, taken from Go's model catalogue (USD per 1M
  tokens: input, cacheRead, output).
  - render.py inlines them into `config.modelCatalog`, over agentgateway's built-in catalog, under
    provider `openai`, the gateway's OpenCode Go route.
  - The gateway reloads the catalog without a restart.
- **render.py refuses a profile whose model has no price.** A USD budget charges nothing for a request it
  can't price, so a missing price would silently switch off the guard. It also checks every price as a
  plain decimal string. Reason: `agentgateway --validate-only` accepts an inline catalog with an unknown
  rate field (tried 2026-12-13), so it can't be relied on to catch mistakes there.
- **The comments now say what windows really are:** fixed 24h periods from midnight UTC. agentgateway
  calls the field `rolling`, but its schema says the windows are aligned to the epoch.

## Consequences
- A day's limit now covers about 150 runs like the review above, and a runaway agent still can't use up
  Go's week on its own.
- **The sum of the agents' limits is what can drain Go's pool:** 3 agents at $5 make $15/day at most.
  Lower `usd_per_day` before adding many agents.
- **Go's 2× weekday peak** (01–04 and 06–10 UTC) can't be expressed: catalog tiers vary only by context
  size and service tier. At peak, Go can be charged up to twice what the gateway counts.
- **Prices change.** Re-check `gateway/model-catalog.json` when Go's prices or our models change. A new
  model needs a price before any profile can use it.
- **Claude:** passthrough Claude requests are logged too, and the built-in catalog probably prices them.
  Before Claude is enabled (ADR 0009), decide whether subscription usage should count against the USD
  budget.
- Changing a budget needs only `install.sh` and `agentctl reload` (ADR 0016), not a respawn or a gateway
  restart: the gateway's keys are rendered from the profiles each time. The new budget names started
  their counts from zero.
- **Verified on the host 2026-12-13:**
  - A Flash call (1,567 input tokens, 256 of them cache reads, 3 output) logged
    `agw.ai.usage.cost.total` = `0.000199218`. That's exactly 1,311 × $0.15 + 256 × $0.003 + 3 × $0.60
    per 1M tokens. So our catalog entry is the one matched (provider `openai`, model id exact), and
    cache-read tokens are subtracted from input, not charged on top.
  - The gateway logged `model catalog loaded` at startup: 23 providers, 1,142 models, counting the
    built-in catalog.
- ~~Check that `GET /api/budgets/status` shows `usd-24h` usage.~~ **Yes** (2026-12-13, through
  `agentctl ps` after the gateway image gained `curl`): the reviewer's day stood at $0.08 of $5.
