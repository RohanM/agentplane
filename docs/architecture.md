# agentplane: architecture and roadmap

Status: living document (originated as PLAN.md, 2026-12-08). Decisions are recorded in `decisions/`. Host: Ubuntu 24.04, 8 cores, ~8 GB usable RAM, KVM available.

"Review H1", "H5" etc. refer to an external safety review of commit `f071afe` (2026-12-09). Its findings were acted on in `232c466` and are tracked in this document; the review itself was never committed and was retired on 2026-12-13.

## 1. Goals

- Run ZeroClaw as a Telegram-driven agent, and pi as a coding agent (ADR 0012), each **holding no service secrets** beyond its own gateway token. The exception is Claude (ADR 0009): a Claude-enabled agent also holds the operator's Claude subscription token (ADR 0017), because only the unmodified Claude Code binary may use it.
- All **credentialed** traffic (LLM providers, MCP backends with keys) goes through one gateway (agentgateway). The gateway injects credentials, enforces allowlists, logs calls and counts tokens.
- Each agent profile chooses its network mode. `web` allows guarded internet egress. `sealed` has no egress, and everything goes through the gateway (§3).
- Keep the shape of the "infinite agent plane": agents are disposable OCI containers, each with its own identity (token), budget and tool allowlist. The isolation runtime can be swapped (runc → gVisor → Kata/Firecracker) without changing anything else.
- The operator stays unprivileged. A dedicated `agentplane` user owns the stack, and the operator drives it through a narrow `agentctl` command.

## 2. Decisions so far

| Topic | Decision |
|---|---|
| Isolation runtime | Docker + gVisor (`runsc`). Agent image kept runtime-agnostic. |
| Docker access | Only the `agentplane` system user is in the `docker` group. The operator uses `sudo -u agentplane agentctl …`. |
| Gateway | agentgateway (Rust, ~35–45 MB RSS) for both the LLM and MCP routes. LiteLLM only if budget caps turn out to need it. |
| LLM providers | OpenCode Go (OpenAI-compatible, via the gateway) is ZeroClaw's main model. Claude only through the unmodified Claude Code CLI on the operator's subscription, passed through the gateway; no Anthropic API key (ADR 0009). |
| Channel | Telegram (long polling, outbound only, so no ingress needed). |
| Network mode | Per profile. The first assistant uses **`web`**: egress allowed, but private/LAN/host ranges are firewalled and DNS is logged. `sealed` is kept for sensitive agents. |
| Telegram token | Held by the gateway, for every profile; agents use a dummy token (ADR 0007). |
| Autonomy | Full, inside the sandbox: no approval prompts or in-agent allowlists. The sandbox, network mode and gateway are the guardrails (ADR 0011). |
| Agent kinds | ZeroClaw (Telegram) and pi (tmux + one-shot tasks via `agentctl attach`/`run`), set by the profile's `kind` (ADR 0012). |
| MCP transport | ZeroClaw `transport="http"` → agentgateway Streamable HTTP. (`sse` failed in the spike.) |
| Budgets | agentgateway per-key budgets (hard 429, SQLite-persisted) for OpenCode Go: a daily USD budget priced from `gateway/model-catalog.json`, with a high token backstop (ADR 0015). Claude is bounded by the subscription's plan limits (ADR 0009). No LiteLLM (ADR 0003). |
| DNS resolver | blocky, with a CSV query log and optional denylist (`web` only). |
| Config rendering | agentctl renders every config. Secrets come from files/env, in the gateway only (ADR 0008). |

## 3. Architecture

```
 operator ──sudo -u agentplane──► agentctl ──► docker (as agentplane)

  ap-web (bridge, egress allowed)            ap-sealed (--internal, no route out)
 ┌──────────────────────────────────┐       ┌──────────────────────────────────┐
 │ zc-assistant  [profile: web]     │       │ zc-<x>  [profile: sealed]        │
 │  • LLM  → gateway:4000           │       │  • LLM  → gateway:4000           │
 │  • MCP  → gateway:3000/mcp       │       │  • MCP  → gateway:3000/mcp       │
 │  • web_fetch/search/http: direct │       │    (fetch/search via MCP)        │
 │  • Telegram: direct or gateway   │       │  • Telegram → gateway:4100       │
 │  • DNS → ap-dns (logged)         │       │                                  │
 └──────┬───────────────────────────┘       └─────────────┬────────────────────┘
        │  DOCKER-USER firewall: drop RFC1918,            │
        │  link-local, CGNAT, host, ULA (gateway +        │
        │  resolver are the only internal exceptions)     │
        ▼                                                 ▼
    internet            gateway (agentgateway) ◄── secrets: /etc/agentplane/secrets
                        on ap-web, ap-sealed, ap-mcp, ap-egress; no host ports
                              │
                  Anthropic · OpenCode Go · Telegram · MCP backends (on ap-mcp)
```

Every container in either mode uses `runsc`, a read-only rootfs, `cap-drop ALL`, uid 10001, a memory and pids limit, and only its own `/workspace` + state volumes.

### Network modes

| | `web` | `sealed` |
|---|---|---|
| Internet egress | Yes, except private/LAN/host/metadata ranges (firewall) | None (`--internal`) |
| Secrets in agent | Gateway token (+ the operator's Claude subscription token if Claude-enabled, ADR 0009, 0017) | Same; the token can only leave via the gateway's Anthropic route |
| Built-in `web_fetch`, `web_search_tool`, `http_request` | Work directly | Disabled; replaced by MCP fetch/search behind the gateway |
| Shell `git clone`, `pip install`, `curl` | Work | Fail |
| Audit | Gateway logs (LLM/MCP) + DNS query log | Gateway logs everything, with arguments |
| Use for | General assistant, research, coding with public deps | Sensitive data, bulk untrusted content, credentialed actions |

- In both modes the gateway's ports are reachable only from the agent networks. It **publishes no host ports**, except metrics/admin bound to `127.0.0.1`.
- **The `web` firewall is the security control, not ZeroClaw's own setting.** `allow_private_hosts=false` covers only ZeroClaw's HTTP tool, not shell `curl`.

### Orchestration: outside agentplane (ADR 0028)

agentplane runs sandboxed agents and knows nothing of issues or tasks. What agents work on is decided in
`orchestration/` (the tracker, `orchestrate`, later reviews and pipelines), which runs as the operator from
their clone, is never installed, and reaches the stack only through `sudo -u agentplane agentctl`
(`status --json` for its state) and `bin/agent-fetch`. Same repo for now; its own once a second project or
orchestrator needs it.

## 4. ZeroClaw tools: keep, replace or disable

ZeroClaw defaults to the **full** tool catalog. Built-in network tools connect directly and deliberately ignore proxies (to pin DNS). They work in `web` mode. In `sealed` mode they would fail, so they are disabled there and replaced through the gateway.

| Tool(s) | Plan | Notes |
|---|---|---|
| `shell`, `file_read/write/edit`, `glob_search`, `content_search` | **Keep** | Confined to the container's `/workspace`. Keep ZeroClaw's command allow/deny list as defence in depth. The image must include the CLI tools you want the agent to have (git, python3, ripgrep, jq…). |
| `memory_recall/store/forget` | **Keep** | Stored in the agent's state volume. |
| `git_operations` | **Keep (local only)** | No push until GitHub is added via the gateway. |
| `ask_user`, `escalate_to_human` | **Keep** | Routed to Telegram. |
| `cron_*`, `schedule` | **Keep, review later** | Lets the agent run unattended. Fine inside a sandbox, but watch budgets. |
| `spawn_subagent`, `delegate` | **Keep for now** | These are in-process children with the *same* container and identity. Truly isolated spawning comes later via the gateway → `agentctl` (Phase 7). |
| `web_fetch` | **web: keep** · sealed: replace | Sealed: MCP fetch server behind the gateway (e.g. the reference `mcp-server-fetch`). |
| `web_search_tool` | **web: keep** · sealed: replace | Default provider is DuckDuckGo, which needs no key. If you want a keyed provider (Brave/Tavily), consider an MCP search server behind the gateway even in `web` mode so the key stays out of the agent. |
| `http_request` | **web: keep** · sealed: disable | Credentialed APIs always go through gateway-fronted MCP tools, never `http_request` with a key. |
| `file_download` | **Disable** (both modes) | Not granted by the templates (`profiles/web.yaml` lists it as disabled). |
| `browser` | **Disable** | Opt-in anyway. Headless Chromium costs a lot of RAM. Revisit as an MCP Playwright container if needed. |
| ZeroClaw `sandbox` backend | **`none`** | The container *is* the sandbox. ZeroClaw's docker backend would need the Docker socket, which is never allowed, and firejail/landlock inside gVisor add little. |

Implementation: per profile, in `[tools]`, set `optional` to an explicit list (minimal plus the extras above). For `sealed`, also give the network tools empty allowed-domains lists. Exact keys to be confirmed against `zc-schema.json` (Phase 0).

## 5. Phases

### Phase 0: verification (done 2026-12-08)

All tests ran against mocks with fake keys. The test configs and mock servers are in `docs/phase0/`.

| # | Item | Result |
|---|---|---|
| 1 | Budgets | **Pass.** Per-key `budgets` (Tokens/USD, rolling window) block with 429 and persist in SQLite. Charged after the response, so one call can overshoot. `localRateLimit` (tokens per key) also works, but its counts are in memory only. |
| 2 | Per-agent LLM identity | **Pass.** Strict keys with `metadata.user` appear in logs; a metrics label gives per-agent token stats; `allowedModels` per key. The key location needs a CEL expression to accept ZeroClaw's `x-api-key`. |
| 3 | Telegram token | **Pass.** Gateway path rewrite plus a method allowlist plus TLS re-origination; ZeroClaw works with a custom `api_base_url` (long poll, files, `/bind`). Gateway it is (ADR 0007). |
| 4 | OpenCode Go | **Pass (docs read 2026-12-09; in live use since 2026-12-13).** $10/mo (Go Plus $40). Chat completions at `https://opencode.ai/inference/go/openai/v1/chat/completions`, `Authorization: Bearer <console key>`; every API shape serves every Go text model (the console translates). Required headers: a product User-Agent and a stable `x-opencode-session: ses_…` per conversation (ZeroClaw sends neither; the gateway must add them). Limits are a dollar allowance: 20% per 5h window, 50% per week, 100% per month; over the limit requests are blocked unless paid "Extra Usage" is on; `GET …/inference/go/v1/usage` shows the meters. Zero data retention for GLM, Kimi, Qwen, MiniMax, DeepSeek. Tool calling isn't documented, but works (first agent). **Terms: approved (2026-12-13).** Third-party clients and personal use are explicitly fine, and the [Go docs](https://opencode.ai/docs/console/go/) name always-on personal assistants (OpenClaw, Hermes) as supported uses, which covers ours. (Earlier worry: Go asks for "typical coding-agent traffic" and the ToS bans "processes that run or are activated while you are not logged into the Services".) |
| 5 | Gateway secrets | **Pass.** `{file: …}` (hot-reload) or `$ENV` (restart needed). Set `SESSION_KEY`, or the gateway rewrites its config file. |
| 6 | Native tools | **Pass.** The Anthropic provider sends native `tools`. The custom provider needs `native_tools=true`; otherwise it sends no tools and a 64 KB text-protocol prompt. |
| 7 | ZeroClaw config | **Pass.** `profiles/templates/{web,sealed}.config.toml` parse and run. There is no shell deny-list key (allowlist only). The Telegram approval timeout default is 120s (set to 300). The `sandbox_backend="none"` runtime effect is unverified. |
| 8 | Firewall | **Installed and tested (2026-12-09), including a Docker restart; reboot not yet.** `host/firewall/web-firewall.sh`; see item 11 for results. Earlier fixes: the resolver's upstream DNS was blocked, `icc=false` blocked agent→gateway, and one rule wasn't idempotent. |
| 9 | Resolver | **blocky** (CSV query log, denylists). CoreDNS logs to stdout only, with no blocklists. |

Still to verify in Phase 1 (needs Docker/gVisor):

10. The ZeroClaw image runs under `runsc` with a read-only rootfs and non-root user.
11. Egress tests. **Run 2026-12-09 with `tests/firewall-check.sh` (temporary, removed afterwards; recover with `git show 114da14:tests/firewall-check.sh`; stand-in gateway and peers, agent container flags under `runsc`): 19 passed, 0 failed, 1 skipped.**
    - `web`, reachable: internet (1.1.1.1:443), stand-in gateway :4000.
    - `web`, blocked (all by DROP, i.e. timeout): other gateway ports, another agent on the bridge, the host via bridge IP and LAN IP, the LAN router on 443/53 (80 skipped: closed from the host too), 169.254.169.254 (no control possible), outside DNS over UDP/TCP 53, DoT 853.
    - `sealed`, reachable: stand-in gateway :4000. Blocked: other gateway ports, another agent, the host via bridge IP and LAN IP, the internet.
    - Agents get addresses from the dynamic range (`.129` onward); the bridge itself is `.128`, the first address of `--ip-range`. Harmless.
    - Spoofed source (review H1): not really tested. gVisor refused to bind an address the container doesn't own (`IP_FREEBIND` → "Cannot assign requested address"), and raw sockets need `CAP_NET_RAW`, which agents don't have. Plain UDP from `ap-web` to `ap-egress` was blocked. The firewall no longer trusts source addresses either way.
    - So `runsc` traffic does pass through host netfilter, including between containers on the same bridge.
    - Docker restart (`--restart-docker`, second run: 23 passed, 0 failed, 1 skipped): all four jumps came back, ours still first in `DOCKER-USER`; internet still open and the host still blocked from `ap-web`.
    - **Still to test:** a reboot (same unit, so expected to hold: after boot, `sudo iptables -S DOCKER-USER` should start with the two `AP-` jumps); DNS attribution in the resolver log (review H5, needs the real resolver); IPv6.
    - **Docker's embedded DNS doesn't work under `runsc` (found 2026-12-13, first spawn):** inside the sandbox `127.0.0.11` is gVisor's own loopback, so every lookup failed, including `gateway`; by IP the gateway was reachable. Agents now get `gateway` in `/etc/hosts` and their own `resolv.conf` (web: the resolver directly, which also gives the DNS log the agent's own IP, review H5; sealed: none). Docker had also copied the host's tailnet search domain into the container; the agent's `resolv.conf` has none. The gateway (also `runsc`) hit the same problem on its first real outbound call (`getUpdates` -> "DNS resolution failed for api.telegram.org"); it now uses the resolver, then 1.1.1.1.
    - **Config hot-reload doesn't work under `runsc` from the host:** gVisor only reports file changes made inside the sandbox, so the gateway never saw a config replaced on the host (the same swap reloads natively). agentctl now writes the validated config from inside the gateway container and checks the gateway log for the reload.
12. RAM per component (`docker stats`). **Infrastructure measured 2026-12-13, idle:** gateway 32 MiB (limit 256), resolver 30 MiB (limit 128). Agents still to measure.
13. Real Telegram through the gateway: the TLS route, and multipart uploads. **TLS route verified 2026-12-13** with the first agent (getUpdates, setMyCommands, sendChatAction, setMessageReaction, sendMessage: all 200). Multipart uploads still untested.
14. `sandbox_backend="none"` behaves as intended.

### Phase 1: host preparation (privileged; you run these)

Deliverable: `host/setup-host.sh`, reviewed by you before running with sudo. Idempotent.

1. Install gVisor from its official apt repo. Register `runsc` in `/etc/docker/daemon.json` (`"runtimes": {"runsc": {"path": "/usr/bin/runsc"}}`) and restart Docker.
2. Create the system user `agentplane` (no login shell, home `/var/lib/agentplane`) and add it to the `docker` group.
3. Create directories:
   - `/opt/agentplane/`: images, compose files and configs, owned by root, read-only to `agentplane`
   - `/etc/agentplane/secrets/`: provider keys, Telegram token and MCP backend keys. `root:agentplane 0640`, mounted into the gateway only. Exception: `claude/operator.oauth_token`, passed by `agentctl` to Claude-enabled agents' containers only (ADR 0009, 0017).
   - `/var/lib/agentplane/agents/<id>/{workspace,state}`, owned by uid 10001
   - `/var/log/agentplane/`: gateway logs
4. Create the Docker networks with fixed subnets: `ap-web` (bridge), `ap-sealed` (`--internal`), `ap-mcp` (`--internal`) and `ap-egress`.
5. Install the `web` firewall rules from Phase 0 item 8, persisted via a systemd unit or `iptables-persistent`, so they're re-applied after Docker restarts. Run the resolver container (CoreDNS/blocky) on `ap-web` with query logs written to `/var/log/agentplane/dns.log`.
6. Install `/usr/local/sbin/agentctl` (root-owned, 0755) and the sudoers drop-in:
   ```
   <operator> ALL=(agentplane) NOPASSWD: /usr/local/sbin/agentctl
   ```
   This runs as `agentplane`, never as root.
7. Verify the rules: from a throwaway `runsc` container on `ap-web`, confirm the LAN, host and metadata ranges are blocked and the internet is reachable.

### Phase 2: gateway

Built 2026-12-09 (ADR 0010): `images/gateway`, `images/resolver`, `agentctl up/down [gateway|resolver]`, units ordered after the firewall. Gateway routing verified against mocks.

**First real run 2026-12-13:** `agentctl up gateway` built the image, validated the config and started `ap-gateway` (172.30.10.2 on ap-web, 172.30.20.2 on ap-sealed) under its unit, which is enabled. It listens on 3000, 4000 and 4100, admin on the container's loopback only. v1.8.1 warned that `config.logging.fields` is deprecated; the template now uses `frontendPolicies.accessLog` (checked with the pinned binary: no warnings, same 401 on a missing key). No traffic through it yet: real OpenCode Go, Claude Code and Telegram calls come with the first agent.

- Release binaries in minimal images, checksums from `versions.env` (agentgateway v1.8.1, blocky v0.38.0).
- Config rendered by `agentctl` to `/var/lib/agentplane/gateway/config.yaml` and validated before each start:
  - `:4000` LLM route: OpenCode Go (key injected) and Anthropic (pass-through of each agent's Claude Code subscription token, no key; ADR 0009). Require a per-agent gateway token (`x-agentplane-token` header for Claude Code). JSON access logs. Token metrics.
  - `:3000` MCP: per-agent bearer token, a CEL tool allowlist per agent, and tool arguments logged (a startup-only setting). There are no backends at first. Add `fetch` and `search` on `ap-mcp` when the first `sealed` agent is created, or a keyed search provider is wanted.
  - `:4100` Telegram route, only if Phase 0 chooses the gateway option (it is always needed for `sealed`).
  - Budgets/limits per the Phase 0 result.
  - `:4101` notify: `agentctl notify` only, not reachable from agents (ADR 0029).
  - Metrics on `127.0.0.1:15020` and admin UI on loopback only.
- Logs: the gateway logs JSON to stdout (`journalctl -u agentplane-gateway`, `agentctl logs gateway`). TODO: decide on a file under `/var/log/agentplane` with logrotate, or journald retention.
- The resolver (`ap-dns`, blocky) runs on ap-web at `AP_WEB_RESOLVER_IP`, query log in `/var/log/agentplane/dns/`.
- Supervised by `agentplane-gateway.service` / `agentplane-resolver.service` (`User=agentplane`, `docker start -a`), which `agentctl up` enables.

### Phase 3: agent image and config

**Built 2026-12-13; first run on the host the same day (Phase 5):** `agentctl spawn <profile> [name]` and `destroy <name> [--keep-workspace]`, with `bin/render.py` rendering the agent config and the gateway's per-agent keys (LLM key with `allowedModels` and daily USD and token budgets (ADR 0015), MCP key). Checked off-host: the rendered config parses in ZeroClaw v0.9.0; ZeroClaw doesn't write `config.toml` at startup, so it is mounted read-only; the gateway hot-reloads added and removed keys. ZeroClaw resets a malformed config section to defaults with only a warning (exit 0), so `spawn` fails on that warning. Not yet: Claude Code in the image (profiles refuse `claude_code.enabled: true`), and profiles with `mcp_tools` (needs MCP backends), so of the ZeroClaw profiles only `web` can be spawned (the pi profiles are ADR 0012, 0017).

- `Dockerfile`: a slim Debian base. Add the ZeroClaw v0.9.0 release tarball (sha256 pinned), git, python3, ripgrep, jq and ca-certificates. Run as user 10001 with entrypoint `zeroclaw daemon`.
- The config is generated per agent by `agentctl` from a profile template:
  - A custom `opencode-go` provider with `uri=http://gateway:4000/v1`, `api_key=${AGENT_TOKEN}` and `native_tools=true`. No `anthropic` provider (ADR 0009).
  - For Claude-enabled profiles: `[claude_code]`, with the container env holding `CLAUDE_CODE_OAUTH_TOKEN`, `ANTHROPIC_BASE_URL=http://gateway:4000` and the gateway token in `ANTHROPIC_CUSTOM_HEADERS`. The image installs the pinned Claude Code binary.
  - `[[mcp.servers]] name="gw" transport="http" url="http://gateway:3000/mcp"` with header `Authorization=Bearer ${AGENT_TOKEN}`, plus an `mcp_bundles` entry.
  - `[channels.telegram.home]` with `enabled=true`, and either `api_base_url=http://gateway:4100` or the bot token direct (per Phase 0). `[peer_groups.telegram_home] external_peers=["<your numeric Telegram ID>"]`.
  - Autonomy: full (ADR 0011): `level = "full"`, `allowed_commands = ["*"]`, no approval gates. (Until 2026-12-13: supervised, with Telegram approvals and a shell allowlist.)
  - The tool selection from §4 for the profile's network mode, and sandbox `none`.
- Container flags (`--network` comes from the profile; DNS is a mounted `resolv.conf`, not `--dns`; no restart
  policy: a systemd unit per agent supervises the container, ADR 0010):
  ```
  --runtime=runsc --network ap-web|ap-sealed --read-only --tmpfs /tmp
  --cap-drop ALL --security-opt no-new-privileges --user 10001
  --memory 1g --pids-limit 256
  -v /var/lib/agentplane/agents/<id>/workspace:/workspace
  -v /var/lib/agentplane/agents/<id>/state:/home/zc/.zeroclaw
  ```
- Never mount `/var/run/docker.sock`, `/etc/agentplane` or anything from the operator's home directory.

### Phase 4: `agentctl`

This is a small bash script (Python later if it grows). It accepts only fixed subcommands and profile names, never free-form Docker arguments.

| Command | Action |
|---|---|
| `agentctl status [--json]` | gateway and agent containers, RAM, uptime; `--json`: the same state for scripts (kill switch, units, agents, installed profiles, the name rule; ADR 0028) |
| `agentctl ps` | per agent, now: state, CPU, memory, context size, tokens and cost today, budget used (ADR 0014) |
| `agentctl up [gateway\|<agent>]` / `down …` | start or stop; agents keep running across a gateway restart (ADR 0016) |
| `agentctl reload` | re-render and hot-apply the gateway config (keys, budgets, model prices), no restart (ADR 0016) |
| `agentctl logs <agent\|gateway> [-f]` | tail logs |
| `agentctl diag <agent>` | connectivity checks from inside the agent (DNS, gateway ports) |
| `agentctl attach <agent>` / `run <agent> [--json] [--in <repo>] < task` | pi agents only: join the agent's tmux session / run a one-shot task from stdin (ADR 0012) |
| `agentctl spawn <profile> [name]` | new agent: generate a token, register it with the gateway (key + budget + tool allowlist), render the config, start the container |
| `agentctl recreate <agent>` | rebuild the agent's container from its current profile, image and secrets (new Claude token, rebuilt image, memory/pids/model); keeps workspace, state and gateway token (ADR 0019) |
| `agentctl destroy <name> [--keep-workspace]` | stop the agent, revoke its token at the gateway, remove its state |
| `agentctl push <agent> < files.tgz` / `pull <agent> > files.tgz` | copy files into / out of the agent's `/workspace` as a gzipped tar; pulled archives are untrusted (ADR 0013) |
| `agentctl bundle-in <agent> <repo> < x.bundle` / `bundle-out <agent> <repo> > x.bundle` | git into an agent (cloned to `/workspace/<repo>`) and its branches back as a bundle; fetch them with `bin/agent-fetch` into `refs/agents/<agent>/*` (ADR 0020) |
| `orchestration/bin/orchestrate [--issue ID] [--profile P] [--no-review] [--dry-run]` (run by you, not agentctl) | one tracker task: claim, spawn `t-<id>`, `bundle-in`, `run --in agentplane`, `agent-fetch`, destroy (ADR 0026); then an Opus reviewer `r-<id>` reviews and fixes it, and approved work with passing checks is fast-forwarded into your `main` and the issue closed; anything else waits for you. You get a Telegram message either way (ADR 0030) |
| `agentctl stats [--since 1d]` (not built yet) | tokens and calls per agent and model, from the gateway access log |
| `agentctl notify < message` | a short plain-text message to your Telegram chat, sent through the gateway (the bot token stays there; ADR 0029) |
| `agentctl kill-all` / `resume` | emergency stop: kill all agents and the gateway, gateway config deny-all, spawn/recreate/up refused until `resume` (ADR 0023) |

Profiles live in `/opt/agentplane/profiles/<name>.yaml` and set the network mode (`web`/`sealed`), the model(s), budget, ZeroClaw tool selection, MCP tool allowlist, memory limit and channel.

### Phase 5: first agent live

**First agent live 2026-12-13:** `agentctl spawn web assistant`; a Telegram message got a reply. Gateway log for one short exchange: two `deepseek-v4.1-flash` calls (3,069 and 11,372 input tokens, 2,432 from cache; 19 output), both attributed to `assistant`, ~1.2 s each. Smoke tests below still to run.

1. Create the bot with BotFather and put the token in `/etc/agentplane/secrets/`.
2. Run `agentctl spawn web assistant` and pair from Telegram (`/bind` code, or a pre-set numeric ID).
3. Smoke tests (`web` profile):
   - chat
   - a shell command in the workspace (runs without an approval prompt, ADR 0011)
   - built-in `web_fetch` and `web_search_tool`
   - LAN, host and metadata access from the shell (should fail)
   - the lookups appear in the DNS log
   - a gateway call with a wrong token (should get 401)
4. Check `agentctl ps` and the gateway logs (`agentctl stats` isn't built yet).

### Phase 6: operations

- **Updates:** pin versions and digests. To update, bump the pin, read the release notes, rebuild, then `agentctl up gateway|resolver` or `agentctl recreate <agent>` (ADR 0019). (LiteLLM's March 2026 PyPI compromise is a reminder of why pinning matters.)
- **Backups:** `/var/lib/agentplane/agents/*/workspace` and `state`, plus `/opt/agentplane` configs. Secrets are backed up separately, if at all.
- **Key rotation:** provider keys are changed only in `/etc/agentplane/secrets`, followed by a gateway restart. Agent tokens rotate through `destroy`/`spawn`, or with a future `agentctl rotate`.
- **Monitoring:** a daily `agentctl stats` summary sent to Telegram (via the gateway); alerts on 401/403 spikes, denied tool calls and container restarts/OOMs.

### Phase 7: later (agent-plane growth)

- **Gateway-mediated spawning:** a `spawn_agent` MCP tool on the gateway calls a tiny broker running as `agentplane`, which runs `agentctl spawn` with policy: maximum number of agents, budget no higher than the parent's remainder, an allowed profile list, and depth limits.
- **GitHub:** a GitHub MCP server behind the gateway with a fine-grained token or GitHub App, plus a repo allowlist.
- **Stronger isolation:** Kata Containers or Firecracker as an alternative runtime for higher-risk profiles. Same image, different `--runtime`.
- **Rootless Docker** for `agentplane`, if the AppArmor userns trade-off is acceptable.
- Possibly a local model, if RAM allows (it probably doesn't on this box).

## 6. RAM budget (estimates; spike measured native RSS)

| Component | Estimate |
|---|---|
| agentgateway | ~50 MB |
| ZeroClaw daemon (per agent) + gVisor overhead | ~100–150 MB |
| DNS resolver (CoreDNS/blocky) | ~20–40 MB |
| MCP fetch + search backends (only for `sealed`) | ~100–200 MB |
| LiteLLM + Postgres (only if needed) | ~500–600 MB |
| **Total, 1 agent, no LiteLLM** | **~0.3–0.4 GB** |

There is room for 10+ concurrent agents. The real limit will be what agents *run* in their shells (builds, Python), which is capped by `--memory`.

## 7. Residual risks

- **Prompt injection via fetched or searched content** is the main risk. Agents act without approvals (ADR 0011), so the mitigations are the sandbox, the network mode, no secrets in the agent, the gateway's allowlists and budgets, and the kill switch.
- **Exfiltration of workspace or conversation data** in `web` mode, through any tool or shell. In `sealed` mode it's still possible through MCP fetch unless fetch is domain-allowlisted. Accepted for the general assistant. Keep sensitive data in `sealed` agents only.
- **`web` mode: arbitrary downloads and code** (`pip install`, `curl | sh`) inside the sandbox. This is contained by gVisor, the read-only rootfs, resource limits and disposable containers.
- **`web` mode: your IP's reputation** if the agent is steered into scanning or spamming. Mitigations: DNS logs, alerts, and the `agentctl kill-all` kill switch.
- **The firewall is the LAN boundary in `web` mode.** If Docker restarts and the rules aren't re-applied, the LAN is exposed. Phase 1 persists them, and a smoke test checks them. Units fail closed without them (ADR 0024).
- **The gateway holds every secret but the Claude tokens.** Keep its config minimal, pin it, give it no host ports, and run it as a non-root user in its container.
- **A Claude-enabled agent holds the operator's subscription token** (ADR 0009, 0017). Claude Code's own tools can read it, and in `web` mode a prompt-injected agent can exfiltrate it. Mitigations: `sealed` mode for sensitive work (the per-call approval was dropped, ADR 0011). How to revoke a token quickly is still unknown.
- **pi has no approvals or tool allowlist of its own**, and its extensions run with its full permissions (ADR 0012). Add only reviewed extensions, baked into the image.
- **Subscription usage limits.** Plan limits assume ordinary, individual use. Several always-on Claude-enabled agents may hit them or draw enforcement.
- **`agentplane` is effectively root** (docker group). Only systemd units and `agentctl` run as it.
- **The Telegram bot token, if it ends up held by the agent (Phase 0 fallback),** could be used to impersonate the bot. It is revocable via BotFather.
- **gVisor syscall compatibility:** some tools may misbehave under `runsc`. Fall back per profile to runc plus a tighter seccomp profile.

## 8. Open items

Current plan: [self-hosting MVP](plans/self-hosting-mvp.md) (agents developing agentplane).

- [x] Phase 0 (see §5)
- [ ] Phase 1 verifications (items 10–14)
- [ ] Your numeric Telegram user ID (or use `/bind` pairing on first run)
- [x] OpenCode Go (ZeroClaw's main model, ADR 0009):
  - [x] Terms: approved 2026-12-13; the Go docs name assistants such as OpenClaw and Hermes (Phase 0 item 4)
  - [x] Default model: `deepseek-v4.1-flash`, tool calling working (first agent, 2026-12-13)
  - [x] Gateway adds the User-Agent and `x-opencode-session` headers
  - [ ] ZeroClaw: session id is per agent, not per conversation (ZeroClaw sends no conversation id; pi sends its own, ADR 0012). Probably hurts Go's prompt caching and routing: find a way to get a per-conversation id (a ZeroClaw header or field the gateway can map, or a ZeroClaw change), and compare cache hits in the gateway log before and after
- [ ] ADR 0009 verifications: gateway pass-through of subscription OAuth (works through `pi-claude`, reported 2026-12-16), `claude_code` env passthrough (ZeroClaw), token revocation, Claude Code pinning
- [ ] Claude-Code-only agent kind: image, profile, channel
- [ ] Search: DuckDuckGo default (no key) for now; Brave/Tavily via gateway MCP later?
- [ ] Which CLI tools to put in the agent image, and the matching `allowed_commands`
- [ ] `sealed` fetch-domain policy (when the first sealed agent is needed)
- [ ] Gateway agent keys as `keyHash` instead of plaintext
- [ ] pi agents (ADR 0012): first agent live 2026-12-13 (attach, run and prompt caching verified). Image tags now change with `images/` contents (ADR 0014). Next: our own pi package (extensions, skills, subagents; after nateberkopec/agent-stuff); MCP via the gateway; Go models on non-OpenAI APIs
- [ ] `agentctl recreate assistant` to pick up full autonomy (ADR 0011) with its state kept (ADR 0019; not yet run on the host)
- [ ] Messaging between agents: deferred until the basics work (pi-messenger/pi-intercom need state shared between containers)
