# 0014: `agentctl ps`, a live view of what agents are doing

Date: 2026-12-13 · Status: accepted (built 2026-12-13; not yet run on the host)

## Context
The first long `agentctl run` (a repo review by a pi agent, 2026-12-13) showed how little we can see
of a running agent:
- `status` gives container state, CPU and memory.
- The only view of the agent's progress is the gateway's JSON access log, filtered by hand with
  `grep | jq`. It's capped at the last 200 lines.
- Nothing shows how much of an agent's daily token budget is left. Every call resends the whole
  conversation, so a long run uses up its budget quickly: about 35 calls at 2M tokens. When the budget
  runs out, the run dies with a 429 partway through, with no warning.

`stats` (planned, not built) covers history. Nothing covers "now".

## Decision
Three commands, each answering one question:

| Command | Question |
|---|---|
| `status` | Is the plane healthy? Units, infrastructure containers, one line per agent. Its `docker ps` and `docker stats` tables move to `ps`. |
| `ps` | What is each agent doing right now? |
| `stats [--since 1d]` | What did they use? Totals per agent and model. |

`ps` takes no arguments; for a live view, run it under `watch -n2`. It is read-only, like `status`,
`logs` and `diag`. Sample output:

```
AGENT      KIND      STATE    CPU   MEM        CTX   IN 24h (cached)  OUT 24h  BUDGET 24h       LAST CALL
reviewer   pi        working  16%   175M/1G    85k   1.1M (86%)       2.4k     57% of 2M        3s ago
pi         pi        idle     0%    112M/1G    -     0                0        0% of 2M         -
assistant  zeroclaw  idle     2%    39M/1G     8k    120k (70%)       3.1k     6% of 2M         2h ago
```

### Columns and where each comes from
- **AGENT, KIND**: `$AGENTS_DIR/*/token` and `agent_kind`, as in `status`.
- **CPU, MEM**: one `docker stats --no-stream` call for the running agent containers.
- **BUDGET**: the gateway's admin API, `GET /api/budgets/status`, all keys at once. It returns
  `budgets[]` with `apiKeyName`, `limit.amount`, `usage.used`, `usage.remaining`, `usage.exceeded` and
  `window.end`. This is exact, and it is the same count that enforcement uses. Show `EXCEEDED` in place
  of the percentage once a budget runs out, and when it resets (`window.end`; windows are epoch-aligned,
  not rolling from the first call).
- **CTX**: `input_tokens` of the agent's latest LLM call, roughly the current conversation's size.
- **IN, OUT, LAST CALL, STATE**: per-call records for the last 24h.
  - IN shows the share of cache reads (`cache_read.input_tokens`) in parentheses.
  - STATE is `working` if the last call was under 60s ago or ended in `tool_calls`, otherwise `idle`.
    It is `down` if the container isn't running.

### Reaching the gateway
The admin API listens on `localhost:15000` inside the gateway container. It must never be reachable
from an agent network: anyone who can reach it can read and create keys. So `ps` asks from inside the
container, with `docker exec ap-gateway curl -s http://localhost:15000/api/budgets/status`. The command
is fixed; only the response comes back.
- The gateway image has no `curl` yet. Adding it to `images/gateway/Dockerfile` is the smallest change.
- Not chosen: an admin socket on the `/data` volume. gVisor doesn't share Unix sockets with the host
  without `--host-uds`.
- Not chosen: reading `gateway.db` from the host. A sqlite file in WAL mode depends on shared memory
  (`-shm`), which isn't kept consistent across the gVisor boundary. We already saw the sandboxed
  gateway miss host-side file changes (architecture §gVisor gotchas).

### Per-call records, in two steps
1. **First version:** `docker logs --since 24h ap-gateway`, parsed by a new `render.py usage`
   subcommand. It reads stdin and prints one TSV row per agent, and the Python stays in one place.
   About 3k log lines a day, mostly Telegram polling, so this is cheap. Docker logs reset when the
   gateway is recreated (`up gateway`), so the window is "24h or since the gateway started"; `ps`
   says so in a footer when that's shorter.
2. **Later, shared with `stats`:** the gateway already writes every LLM call to the `request_logs`
   table in `gateway.db`, since `config.database` is set (agentgateway docs, "Store logs in a
   database"). Querying it from inside the container, through the admin API that `agctl standalone
   analytics` uses, gives history beyond the log's reach.

## Open questions (`TODO`, each with how to check it)
- ~~Do budgets count cached input tokens at full weight?~~ **Yes**, for `Tokens` budgets (seen
  2026-12-13: the reviewer's 429s started exactly at input + output = 2M). Budgets are now in USD,
  with a token backstop (ADR 0015), so BUDGET shows the `usd-24h` budget, with `tokens-24h` as well
  once that passes about 50%.
- **The admin endpoint behind `agctl standalone analytics`** and its query parameters (step 2).
  - To check: the agctl reference, or `curl localhost:15000/api/...` from inside the gateway once `curl`
    is there.
- **Does the budget-status response contain only key names**, never key values?
  - The documented example has only `apiKeyName`.
  - To check: one real call before `ps` prints anything from it.
- **One CTX per conversation.** A pi agent's TUI and `run` sessions share one key, so CTX shows
  whichever called last. Splitting them needs `x-opencode-session` in the access log
  (`frontendPolicies.accessLog.add`).
  - To check: whether that header can be referenced there.
- **Does `request_logs` need pruning?** No retention setting is documented.
  - To check: watch `gateway.db`'s size for a week.

## As built (2026-12-13)
- `status` is unchanged for now. It still shows the infrastructure containers' memory, which `ps`
  doesn't. Trimming it can wait.
- Columns: AGENT, KIND, STATE, CPU, MEM, CTX, IN TODAY (cached %), OUT, COST, BUDGET TODAY, LAST CALL.
  - The window is **today since 00:00 UTC**, not the last 24h, to match the budget windows.
  - BUDGET shows `usd-24h` (ADR 0015), plus `tokens-24h` once it passes 50%.
  - LAST CALL ends in `!N` when N calls failed today, e.g. with a 429.
- `render.py ps` does the parsing. agentctl passes it the agent list, `docker stats`, the budget JSON
  and today's log, each validated (agent names against the name pattern; only `apiKeyName`, budget
  name, limit, used and exceeded are read from the budget response, so nothing else from it is ever
  printed).
- Without the admin API (a gateway image without `curl`, or the gateway down), BUDGET falls back to
  today's logged costs, marked `~`. A footer says when the gateway started after midnight, which means
  the log-based columns undercount.
- **Image tags now include a hash of the image directory** (`agentplane/<name>:<version>-<hash12>`), so
  adding `curl` to `images/gateway/Dockerfile` builds a new gateway image on the next `up gateway`.
  This closes ADR 0012's note that changes to `images/` files didn't trigger a rebuild. Old images stay
  until pruned by hand.

## Consequences
- `ps` makes budget exhaustion visible before it kills a run. That's most of the value.
- One more read-only command that's safe for the operator, or Claude, to run at any time.
- `curl` in the gateway image: a tool reachable only through `docker exec`, which already implies
  agentplane's rights. It adds nothing an agent can reach.
- `status` gets shorter, so anyone relying on its container table will need to use `ps` instead.
