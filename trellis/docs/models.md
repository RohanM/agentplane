<!-- Research note, 2026-12-13. Current choice: deepseek-v4.1-flash for both profiles (profiles/*.yaml).
     Figures are as of that date; prices, limits and ZDR terms change. Re-check before relying on them,
     and especially DeepSeek's ZDR terms after 2026-12-31. -->

# OpenCode Go: Pareto model choices for an always-on tool-using agent (2026-12-13)

## 1. How the allowance works per model
Sources: https://opencode.ai/docs/go/ and https://opencode.ai/go (fetched 2026-12-13); the catalogue go-models.json (`go.monthly_usage`).

- The effective budget varies per model. Docs: "Each model has a monthly limit showing how much usage the plan covers if you use only that model. $1.50 on a model with a $15 limit uses 10% of the monthly allowance, and so does $6 on a model with a $60 limit." The pool is shared across models.
- So the allowance is a PERCENTAGE of a per-model dollar limit. Usage % = (list-price cost of the request) / (that model's limit). Go limits on /go: 5h = 20%, weekly = 50% (resets Mon 00:00 UTC), monthly = 100%. Each response reports its share in `opencode.allowance`, and `/inference/go/v1/usage` gives rolling/weekly/monthly meters.
- Go's per-model limits range from $15 to $100 on the $10 plan. Embedding/decision models are a flat $10 at list price.
- Calls per month = model limit / list cost per call. This assumes the percentage is computed from list price including cache-read pricing and peak multipliers. The docs do not say so explicitly; the catalogue's multipliers and cache prices make it the natural reading (estimate).
- The docs say nothing on multipliers, peak hours or caching in the allowance. The catalogue shows a 2x factor for DeepSeek V4.1 Flash and V4 Pro on Mon-Fri 01:00-04:00 and 06:00-10:00 UTC. I assume that doubles the allowance drawn.
- The /go page lists estimated requests per 5h (Go): DeepSeek V4.1 Flash 43,300; Hy4 flash 60,700; MiMo Flash 30,100; GLM-5.3-Flash 6,320; Haiku 5.5 3,850; Hy4 2,710; Step 5 1,700; DeepSeek V4 Pro 1,040; MiniMax M4 790; Kimi K3.1 Pro 588; GLM-5.4 198; Qwen4 Max 463; Kimi K3 98. The docs say the page's figures are only "estimates" and don't state the token size assumed. They are clearly for small requests, and 43,300 requests in 5h would be 20% of $100, i.e. about $0.0005 per request. They are not usable for 20k-token agent calls.
- Per-model monthly limits ($, Go plan): DeepSeek V4.1 Flash 100; Hy4 flash 100; GLM-5.3 200; Kimi K3.1 Pro, Step 5 (limited time), Hy4, MiniMax-M3, Qwen3.7 Plus, GLM-5.3-Flash, LongCat-2.5, MiMo Flash, Muse Spark 60; Qwen3.8 Flash 30; MiniMax M3.1 Flash 20; all others (Kimi K3, GLM-5.4, MiniMax M4, DeepSeek V4 Pro, Qwen4/3.8 Max, MiMo Pro, Haiku 5.5, GPT-6/5.6 Luna, Grok 4.7, Gemini 4 Argon) 15.
- Overflow: "Use balance" (Extra Usage) covers requests past limits; otherwise requests are blocked.
- Because of the $/limit scheme, a model's allowance is a subsidy factor: DeepSeek V4.1 Flash gives you $100 of list-price usage for $10. GLM-5.3 gives $200 of list usage, which makes it unusually good value for a 1.4/4.4-priced model.

## 2. ZDR status (docs page https://opencode.ai/docs/go/, privacy table)
- 0 days: GLM-5.3-Flash, GLM-5.4, GLM-5.3, Kimi K3.1 Pro, Kimi K3, LongCat 2.5, MiMo-V2.6-Pro, MiMo-V2.6-Flash, Qwen4 Max, Qwen3.8 Max, Qwen3.8 Flash, Qwen3.7 Plus, MiniMax M4, M3.1 Flash, M3, Hy4, Step 5, Hy4 flash.
- 0 days*: DeepSeek V4.1 Flash, DeepSeek V4 Pro. The footnote says the ZDR agreement is renewed monthly and "the current agreement is valid through December 31, 2026". This is 18 days away, so re-check the docs at the start of January.
- 30 days (NOT ZDR): Grok 4.7, GPT 6 Luna, GPT 5.6 Luna, Claude Haiku 5.5, Beam Contributor, Muse Ember 1.1 Free. 55 days: Gemini 4 Argon.
- Not ZDR / trains on data: Muse Spark 1.2 and 1.3 Contributor, Iceman Contributor Free, SubQ Savant 1.4 Free. Free and contributor models are treated as non-ZDR.
- The catalogue `go.zdr` flags match this table.
- The /go page itself only says "Training and retention terms vary by model".

## 3. Quality signals (thin, mostly not tool-calling specific)
I found no BFCL or tau-bench results for these models. Artificial Analysis (AA) has replaced tau2 with tau3-Banking inside its Agentic Index, and the agentic index was not shown for any candidate model.

| Model | AA Intelligence Index | AA cost per task |
|---|---|---|
| Kimi K3.1 Pro | 47 | $3.68 |
| MiniMax M4 (Max) | 47 | $1.74 |
| Qwen4 Max | 43 | $3.27 |
| GLM-5.4 (Max) | 42 | $5.08 |
| Step 5 | 40 | $1.48 |
| Claude Haiku 5.5 (Max) | 37 | $1.87 |
| Hy4 | 35 | $1.03 |
| DeepSeek V4.1 Flash 1017 (Max) | 32 | $0.60 |
| MiMo-V2.6-Pro | 30 | $0.26 |
| MiniMax M3.1 Flash | 29 | $0.49 |
| GLM-5.3-Flash | 28 | $0.58 |
| GPT-6 Luna (Max) | 28 | $0.20 |
| MiMo-V2.6-Flash | 27 | $0.13 |
| Hy4 Flash | 24 | $0.056 |
| DeepSeek V4 Pro 0813 | 23 | $1.77 |

- Source: https://artificialanalysis.ai/leaderboards/models (fetched 2026-12-13; page shows index v5.0.x). GLM-5.3, Kimi K3, MiniMax M3, Qwen3.8 Max, Qwen3.7 Plus and LongCat 2.5 have no usable AA data. Muse Spark has none either.
- The AA Intelligence Index is a general-intelligence composite, not an agentic or tool-use score. It is the best uniform proxy I found. It was fetched via a page summariser, so treat the numbers as indicative.
- DeepSeek V4.1 Flash, vendor-reported (https://deepseek.com/en/news/deepseek-v4-1-flash/, 2026-09-10 post; model updated 2026-10-17): Terminal-Bench 2.1 90.6% (max effort); DeepSWE v1.1 74.2%. An independent Fireworks harness run got 86.5% on Terminal-Bench 2.1. Vals.ai (https://www.vals.ai/comparisons/deepseek_deepseek-v4.1-flash-vs-openai_gpt-5.6-terra) shows 19.7% on Terminal-Bench 4.0, which is a much harder version. Hands-on reviews reportedly found it underperforms its benchmark numbers. Treat the vendor figures as vendor-only.
- Missing: independent tool-calling or agent scores for most others (Hy4 family, Step 5, GLM-5.3, MiMo, LongCat, Qwen3.x). Reasoning-token usage matters too. AA cost per task suggests Kimi K3.1 Pro and GLM-5.4 emit many more tokens per task than a flash model.

## 4. Pareto frontier
Assumptions (estimate): 20k input + 1k output per call, no reasoning-token overhead, list prices from the catalogue, calls = Go monthly limit / list cost. "Cached" assumes 18k of the 20k are cache reads and 2k fresh. Cache write costs are ignored (only some models bill them). Quality proxy is the AA Intelligence Index. Only ZDR models are on the main frontier; the table covers every ZDR, tools-capable model with an AA score.

| Model | Limit | $/call no cache | Calls/mo no cache | $/call cached | Calls/mo cached | AA II |
|---|---|---|---|---|---|---|
| Hy4 flash | $100 | 0.00168 | 59,500 | 0.00047 | 210,500 | 24 |
| DeepSeek V4.1 Flash | $100 | 0.00360 | 27,800 | 0.00095 | 104,800 | 32 |
| MiMo-V2.6-Flash | $60 | 0.00308 | 19,500 | 0.00061 | 98,300 | 27 (dominated by DS Flash) |
| GLM-5.3-Flash | $60 | 0.00350 | 17,100 | 0.00134 | 44,800 | 28 (dominated) |
| MiniMax M3.1 Flash | $20 | 0.00360 | 5,600 | 0.00117 | 17,100 | 29 (dominated) |
| GLM-5.3 | $200 | 0.03240 | 6,200 | 0.01188 | 16,800 | no data |
| Hy4 | $60 | 0.01918 | 3,100 | 0.00492 | 12,200 | 35 |
| Step 5 (limited time) | $60 | 0.02270 | 2,600 | 0.00650 | 9,200 | 40 |
| MiMo-V2.6-Pro | $15 | 0.00957 | 1,570 | 0.00181 | 8,300 | 30 (dominated by Hy4) |
| DeepSeek V4 Pro | $15 | 0.01518 | 990 | 0.00370 | 4,100 | 23 (dominated) |
| Kimi K3.1 Pro | $60 | 0.05000 | 1,200 | 0.01760 | 3,400 | 47 |
| MiniMax M4 | $15 | 0.01910 | 785 | 0.00560 | 2,700 | 47 (dominated by Kimi K3.1 Pro) |
| Qwen4 Max | $15 | 0.03450 | 430 | 0.00885 | 1,700 | 43 (dominated) |
| GLM-5.4 | $15 | 0.03240 | 460 | 0.01188 | 1,260 | 42 (dominated) |

ZDR Pareto frontier (cheapest to best): Hy4 flash, DeepSeek V4.1 Flash, Hy4, Step 5, Kimi K3.1 Pro.
- DeepSeek V4.1 Flash is NOT dominated: only Hy4 flash is cheaper, and it scores lower (24 vs 32).
- Peak hours: weekday 01-04 and 06-10 UTC, DeepSeek calls cost 2x, so the DeepSeek numbers above halve in those windows (about 52k cached or 14k uncached). Hy4 flash has no multiplier in the catalogue, which narrows its price gap at peak.
- Non-ZDR frontier entries (marked): Claude Haiku 5.5 (30-day retention): AA 37, $15 limit, 6,000 calls uncached / 17,000 cached (the catalogue gives a higher price above 100k context, not relevant at 20k). It beats Hy4 (35) on both axes, but retention is 30 days. GPT-6 Luna (28, 17k cached) is dominated by DeepSeek V4.1 Flash. Muse Spark contributor models are very cheap (about 137k cached calls) but train on your prompts, and have no quality data. Free models are unlimited but non-ZDR or limited regions.
- Sensitivity: reasoning output tokens can multiply output cost. Real AA cost per task, not per-call price, favors flash models even more. Unmeasured: real cache hit rate. Telegram agents with a stable `x-opencode-session` header should get high hit rates; the docs say it helps "optimize routing and prompt caching".

## 5. Recommendation
- Cheap default: keep DeepSeek V4.1 Flash (about 28k calls/mo uncached, about 105k cached; halved in peak windows). Nothing in the ZDR set dominates it. Caveats: its ZDR agreement runs only through 2026-12-31, and its Terminal-Bench claims are vendor-reported. Fallback if ZDR is not renewed: Hy4 flash (lower quality but cheaper, ZDR 0 days, no expiry shown) or GLM-5.3-Flash.
- Step-up: Hy4 (AA 35; about 3k uncached / 12k cached calls/mo) or Step 5 (AA 40; about 2.6k uncached / 9k cached) if you can use it; Step 5 is marked "limited time". GLM-5.3 is worth a trial: 6k to 17k calls/mo from its $200 limit, but I found no quality data, so test it yourself.
- Heavy tasks: Kimi K3.1 Pro (AA 47, tied top among ZDR; about 1,200 uncached / 3,400 cached calls/mo). MiniMax M4 has the same index score but is dominated on volume. Use it only for occasional hard tasks, and switch models per task since the pool is shared.
- Verify first: run the same 10 real ZeroClaw tasks on each candidate and read `opencode.allowance` from responses. That measures the real percent drawn per call, including the cache effect and peak factor, which the docs do not specify.
