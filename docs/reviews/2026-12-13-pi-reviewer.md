# Review: `agentplane` (commit `ab9833f`)

## 1. Summary

This is an unusually careful piece of IaC: the invariants in `CLAUDE.md` are mostly *actually implemented* in code, `agentctl` genuinely avoids free-form arguments, and the templates are rendered from a strict allowlist of pattern-checked values. The network isolation design is well thought out (destination-keyed firewall rules, no source-address trust, `icc=false`, a logging resolver, per-agent gateway keys with USD budgets).

The most serious problem I found is not an injection bug but a **fail-open systemd dependency**: the gateway and every agent unit only *`Wants=`* the firewall unit, and the firewall script flushes its own chains in place before rebuilding them. A firewall failure — most plausibly a boot-time race with dockerd recreating the bridges, which the script itself says is unverified — leaves `web` agents running with no `DOCKER-USER` filter, i.e. full LAN and host reachability.

Second tier: the gateway's MCP tool allowlist renders as `rules: []`, which agentgateway treats as *allow everything* (the architecture advertises per-agent tool allowlists); the Telegram listener `:4100` has no authentication at all, so any agent (including `pi` agents that have no Telegram channel) can call `getUpdates` and read every update the shared bot receives; and `install.sh` neither installs nor checks `python3-yaml`, without which the entire toolchain fails.

Correctness-wise the code is good but the *operational* error paths are weak: `up gateway` destroys the working gateway before it knows the replacement can be created (and persistently disables its unit), and there is no locking around the read-modify-write of the gateway config.

## 2. Findings

### F1 — `critical`/`high`: the agent and gateway units fail **open** if the firewall fails

**Location:** `host/systemd/agentplane-agent@.service:5`, `host/systemd/agentplane-gateway.service:5`, `host/systemd/agentplane-pi@.service:5`, `host/firewall/web-firewall.sh:80`

```
host/systemd/agentplane-agent@.service:4  Requires=agentplane-gateway.service
host/systemd/agentplane-agent@.service:5  Wants=agentplane-firewall.service
```

`Wants=` is a *weak* dependency: per `systemd.unit(5)`, "if the listed units fail to start … this has no impact on the validity of the transaction as a whole, and this unit will still be started" (https://www.freedesktop.org/software/systemd/man/latest/systemd.unit.html). So the comment in `agentplane-gateway.service:3` — *"Start only once the agent-bridge firewall is in place"* — is only true about ordering, not about success. If `agentplane-firewall.service` fails, agents start anyway.

That is bad on its own, but `web-firewall.sh` makes it dangerous rather than merely useless, because it rebuilds its chains in place:

```
80: ensure_chain() { $IPT -N "$1" 2>/dev/null || true; $IPT -F "$1"; }
```

The `DOCKER-USER → AP-WEB-EGRESS` jump installed by a *previous* successful run still exists while the chain is flushed and then re-populated one `iptables -A` at a time under `set -euo pipefail`. Any failure after the flush leaves an **empty** `AP-WEB-EGRESS`, so packets fall through to Docker's rules: `icc=false` still blocks agent→agent, but internet, the LAN and the host are all reachable.

Concrete scenarios:
* Reboot (explicitly *not* tested — architecture §5 item 11: "Still to test: a reboot"). `agentplane-firewall.service` is `After=docker.service`, but `docker.service` returns once the daemon's socket is up; bridge devices for existing networks are restored by dockerd around the same time. `web-firewall.sh:60` does `ip link show dev "$br" … || die "bridge $br does not exist"` — if dockerd has not yet brought `br-ap-web` up, the unit fails, and agents start regardless.
* Any single failing `iptables -A` (e.g. `-m multiport` module not loaded, nft/iptables mix-up) aborts the script mid-chain. `install.sh:190` only rejects an *nftables* backend.

**Fix:** make the dependency hard (`Requires=agentplane-firewall.service` in all three units, or `ExecStartPre=/bin/sh -c 'until …'`), and stop mutating live chains: build into a temporary chain (`AP-WEB-EGRESS.new`), `-A` everything, then swap the jump with `iptables -R`/delete+insert, so a failure leaves the previous rules in place. Also add a startup retry/`ConditionPathExists` for the bridges.

### F2 — `high`: the MCP per-agent tool allowlist is rendered as "allow everything"

**Location:** `bin/render.py:208`, `gateway/config.template.yaml:106-108`

```
render.py:208   ("@MCP_RULES@", []), ("@MODEL_CATALOG@", [{"inline": load_catalog()}])):
template:107        rules: @MCP_RULES@
```

It is hardcoded to `[]`, and `render.py` refuses any profile with non-empty `mcp_tools`, so the field can never become non-empty. agentgateway's HTTP authorization semantics (which MCP authorization follows) are explicit: *"If there are no rules, the request is allowed"* (https://agentgateway.dev/docs/standalone/latest/documentation/configuration/security/authorization/http-authz.md), and allowlist semantics only kick in *if at least one allow rule is configured*.

Why it matters: `architecture.md` §5 Phase 2 promises "`:3000` MCP: per-agent bearer token, a CEL tool allowlist per agent", and `docs/architecture.md:16` lists "per-agent allowlists and budgets" as the gateway's job. Today `mcp.targets: []`, so nothing is exposed — but the moment someone adds the first MCP backend (a GitHub token, a fetch server), **every agent's key can call every tool on it**, with no code change that looks security-relevant. The `TODO` in `config.template.yaml:108` ("confirm the CEL variable … in MCP rules") hides this.

**Fix:** refuse to render a gateway config with non-empty `mcp.targets` unless `mcp_tools` is non-empty for every agent, or emit an explicit `deny` default; make the render fail loudly rather than silently emitting `[]`.

### F3 — `medium`: the Telegram route (`:4100`) has no authentication, so any agent can act as the bot and read every update meant for any agent

**Location:** `gateway/config.template.yaml:115-127`

```
115: gateways:
116:   telegram:
117:     port: 4100
```

The LLM (`:4000`) and MCP (`:3000`) listeners have `apiKey: mode: strict`; the Telegram listener has only an `authorization.rules` path allowlist. There is no per-agent identity on `:4100` at all. Consequences:

* `getUpdates` is on the allowlist (`config.template.yaml:127`). All agents share one bot token (`ADR 0007`), so **any** agent — including a `pi` agent whose profile declares no channel — can long-poll the bot's update stream and read the operator's whole conversation with the bot, including messages intended for other agents. It can also consume those updates and break another agent's channel (Telegram delivers an update to one consumer).
* `sendMessage`/`sendDocument`/`sendPhoto` are allowlisted with an arbitrary `chat_id` in the body, so any agent can message any chat the bot can reach.
* Rotation doesn't help: `destroy` revokes the agent's gateway key but `:4100` never checks it.
* The comment at `config.template.yaml:114` ("The token never appears in the gateway logs (only the dummy path does)") means there is also no attribution of which agent did what.

This does not break the "gateway holds the secrets" invariant, but it does break the "enforces per-agent allowlists" role in `CLAUDE.md`, and it is a concrete way for one agent to reach another agent's traffic.

**Fix:** put the same `apiKey` policy on the Telegram gateway as on `:3000`, and (for real isolation) either one bot per agent or a gateway-side filter on `chat_id`/`update_id` per key.

### F4 — `medium`: `install.sh` never installs or checks `python3-yaml`, so a fresh host fails at the first `agentctl` command

**Location:** `install.sh:41-48` (`preflight`), `bin/agentctl:77`

```
install.sh:44   command -v docker >/dev/null || die "docker not installed"
```

`agentctl` calls `python3 -I "$AP_OPT/bin/render.py"` for *every* profile-related operation (`load_profile`, `spawn`, `destroy`, `status`, `up gateway`, `agentctl kind`). `render.py:18` does `import yaml`. PyYAML is a separate package (`python3-yaml`) on Ubuntu 24.04 and is not part of a minimal Python install; nothing in the repo installs or verifies it, and `install.sh --check` passes while the stack is unusable. (I hit exactly this: `python3 -I render.py …` → `ModuleNotFoundError: No module named 'yaml'`.)

Same class of gap: `preflight` checks only `docker`, but `install.sh` needs `rsync` (`:119`), `visudo` (`:129`), `iptables`/`ip6tables`, `gpg`/`curl`, and `cmp`.

**Fix:** add a preflight "toolchain" block (`python3 -c 'import yaml'`, `rsync`, `visudo`, `iptables`, …) and install `python3-yaml` explicitly. Also have `install.sh --check` run `bin/render.py profile` on every shipped profile and `web-firewall.sh` with a `--dry-run` (or at least validate the site CIDRs), so `--check` catches what actually breaks a first install.

### F5 — `medium`: an unpinned gVisor and a floating base image break the "never use latest" invariant

**Location:** `versions.env:21`, `versions.env:24`, `install.sh:74`

```
versions.env:21  GVISOR_APT_CHANNEL=release
versions.env:24  BASE_IMAGE=debian:bookworm-slim
install.sh:74        run apt-get install -y runsc
```

`CLAUDE.md`: *"All versions and checksums are in `versions.env`. Never use `latest`."* The gVisor apt `release` channel tracks the latest release; gVisor's own docs show the pinned form (`apt-get install runsc=<version>` for a "Specific release") — https://gvisor.dev/docs/user_guide/install/. `debian:bookworm-slim` is a moving tag, so a rebuild of today's `images/zeroclaw`, `images/gateway`, `images/resolver` can produce a different image from last month's. Both are marked `TODO`, but a `TODO` in a file whose whole purpose is pinning is still an invariant break, and it is the highest-value supply-chain hardening left (gVisor is the sandbox itself).

**Fix:** pin `runsc=<YYYYMMDD>` and `debian:bookworm-slim@sha256:…` (the pi image already does this correctly with `NODE_IMAGE`), and make `install.sh` refuse to proceed on an unpinned `GVISOR_APT_CHANNEL`.

### F6 — `medium`: `up gateway` destroys the working gateway before it knows a replacement can be created, and persists the unit as *disabled*

**Location:** `bin/agentctl:172-180`

```
172:   apply_gateway_config --no-reload
173:   down_one gateway                       # svc_disable -> systemctl disable --now; docker rm -f
174:   gw_docker create --name ap-gateway …
180:   svc_enable gateway
```

There is no rollback. If `docker create` fails (an IP in the subnet already taken, a network removed by `install.sh`, a bad `--network` string from `site.env`), `set -e` aborts with the gateway container **gone** and `agentplane-gateway.service` **disabled** — permanently, because `systemctl disable` writes the disablement. Every agent unit `Requires=` the gateway, so nothing starts. On the next reboot the plane does not come back by itself.

`up_gateway:184-193` makes this worse: it restarts enabled agents in a loop that calls `agent_kind` → `load_profile` → `render.py`, which `exit 1`s on any broken profile, leaving the remaining agents stopped.

**Fix:** create the new container under a temporary name first (or `docker create` before `down_one`, since names can be reused after `rm`), keep `svc_enable` before `rm` of the old container, and add a `trap` that re-enables the unit and prints a recovery command on failure.

### F7 — `medium`: `destroy` removes the token file *before* the revocation is applied, and there is no atomicity between the two

**Location:** `bin/agentctl:503-507`

```
503:  if [[ -e "$dir/token" ]]; then
504:    rm -f "$dir/token"
505:    apply_gateway_config
```

If `apply_gateway_config` fails — the reload-watch times out (`:142-146`), validation fails, or *another* agent's profile is now unparseable and `cmd_gateway` dies — the key stays live at the running gateway while the agent directory no longer records it. `destroy` then aborts under `set -e` before cleaning the rest of the directory, so the operator sees a half-destroyed agent whose token still authenticates. `agentctl` prints "gateway key for $name revoked" only *after* the call, so the failure mode is silent apart from the renderer's output.

**Fix:** render the new config first, validate, then move the token aside, apply, and only delete it after the reload is confirmed; on failure restore the token file and tell the operator the key is still live (and how to revoke it).

### F8 — `medium`: no locking around the gateway config read-modify-write

**Location:** `bin/agentctl:130`, `bin/agentctl:139-141`

```
130:  render_gateway_config >"$GW_DIR/config.yaml.new"
139:  docker exec -i ap-gateway sh -c 'cat >/data/config.yaml.tmp && mv -f /data/config.yaml.tmp /data/config.yaml' \
140:    <"$GW_DIR/config.yaml.new"
```

Two concurrent `agentctl` runs (spawn in one terminal, destroy in another — both are ordinary operator actions) share the same `config.yaml.new` path and the same in-container `/data/config.yaml.tmp`. Interleaved writes can rename a half-written file into place. agentgateway keeps serving its previous config when a reload fails, which means the failure is *invisible until the next start*, when the gateway comes up with a truncated config — a good way to lose the plane at the worst moment. `spawn`'s `sleep 2` at `:396` also assumes only one writer.

**Fix:** `flock` a lock file (e.g. `$GW_DIR/.lock`) around render+apply, and use `mktemp` for the temporary files.

### F9 — `medium-low` (possible): each agent's *writable* state volume is mounted over its *config* directory

**Location:** `bin/agentctl:288-295` (zeroclaw), `bin/agentctl:302-309` (pi)

```
293:    -v "$dir/state:/home/zc/.zeroclaw" \
294:    -v "$dir/config.toml:/home/zc/.zeroclaw/config.toml:ro" \
```

The `:ro` on `config.toml` protects exactly one filename. Everything else the agent finds in `ZEROCLAW_CONFIG_DIR` is agent-writable, and the same applies to pi (`/home/pi/.pi/agent`, with `models.json` `:ro` but `auth.json` and `models-store.json` writable). If either tool reads any other file from that directory at startup that can influence providers, MCP servers, or policy (pi's cached `models-store.json`; any future `config.d/` or `mcp.json`), a prompt-injected agent can persist a configuration change across restarts even in `sealed` mode. The comment at `:231-234` reasons carefully about `config.toml` but not about the rest of the directory.

I could not verify from the code whether such a file exists in ZeroClaw v0.9.0 / pi 1.10.0, so I mark this **possible**. It is worth checking deliberately (run `strace -f -e trace=openat` on a fresh start) because it is exactly the class of "the sandbox holds" assumption ADR 0011 relies on.

**Fix:** put the writable state in a directory that is *not* the config root (e.g. `-v state:/state` plus `ZEROCLAW_CONFIG_DIR=/home/zc/.zeroclaw` on a tmpfs, with only `config.toml` bind-mounted), so the only config the process can read is the one `agentctl` rendered.

### F10 — `low-medium`: the Telegram bot token is baked into the container's environment record

**Location:** `bin/agentctl:151-159`

```
153:  SESSION_KEY=$(<"$GW_DIR/session_key") TELEGRAM_BOT_TOKEN=$(<"$SECRETS/telegram_bot_token") \
155:    -e SESSION_KEY -e TELEGRAM_BOT_TOKEN \
```

ADR 0010 states the token is "passed through `agentctl`'s environment (`-e NAME`), never on a command line **or in another file**". `docker create -e NAME` copies the value into the container's `Config.Env`, i.e. into `/var/lib/docker` and `docker inspect` output, where it persists for the container's lifetime and is readable by anything in the `docker` group. This isn't an escalation (the `agentplane` user can already read `/etc/agentplane/secrets/`), but it silently widens the places the token lives and contradicts the ADR — and it means `docker inspect ap-gateway` is a way to harvest it.

**Fix:** use the file-based secret path for the Telegram token too (agentgateway supports `{file: …}` and hot-reloads it); at minimum, correct ADR 0010's wording.

### F11 — `low`: the documented `--sysctl net.ipv6.conf.all.disable_ipv6=1` is never applied

**Location:** `host/firewall/web-firewall.sh:11`

```
11: #   (IPv4 only; agents also run with --sysctl net.ipv6.conf.all.disable_ipv6=1)
```

No `--sysctl` appears in `BASE_FLAGS` (`bin/agentctl:61-62`), `agent_docker`, `pi_docker`, or anywhere else (`grep -rn ipv6` finds only this comment). Nothing breaks today — the bridges are IPv4-only and `ip6_guard` drops IPv6 from them — but the header states a hardening step that isn't there, and someone reading it will conclude IPv6 is off in the containers when it isn't.

**Fix:** add the sysctl to `BASE_FLAGS`, or delete the claim.

### F12 — `low`: an unreadable/missing file in an agent directory makes `render.py` traceback and bricks `up`/`destroy`

**Location:** `bin/render.py:186-190`

```
189:        profile = check(NAME_RE, profile_file.read_text().strip(), f"profile in {profile_file}")
```

`read_text()` on a missing `profile` file (or an unreadable directory) raises an uncaught `FileNotFoundError`, and a directory whose name doesn't match `NAME_RE` (a stray `__pycache__`, a `.gitkeep`, a rename by hand) hits `die()` at `:188`. Either way *every* gateway render fails, which means `up gateway`, `spawn` and `destroy` all fail — the plane becomes unmanageable until someone fixes the directory by hand. `load_profile` at `:190` can also `die` for a profile that has been edited since spawn (e.g. a model removed from the catalog), with the same effect.

**Fix:** treat a directory without a readable, valid `profile` as "orphaned" and skip it with a warning to stderr (or a systemd-journal note), rather than aborting the whole render; wrap `read_text` in the `die` path.

### F13 — `low`: the cost catalog's strict rate set can't express cache-write pricing

**Location:** `bin/render.py:32`, `bin/render.py:63-65`

```
32: RATE_FIELDS = ("input", "cacheRead", "output")
63:            if not isinstance(rates, dict) or set(rates) != set(RATE_FIELDS):
```

`set(rates) != set(RATE_FIELDS)` rejects `cacheWrite` (and `tiers`, `tags`, `metadata`), which agentgateway does support (https://agentgateway.dev/docs/standalone/latest/documentation/llm/cost-controls/costs.md — "rates … optionally `Cache read` and `Cache write`", plus `cacheWriteDetails` by TTL). ADR 0015 notes that whether Claude subscription usage should count against the USD budget is still open; when it is decided, Claude cache *writes* are billed and cannot currently be priced, so the USD guard would silently under-count. Also relevant: agentgateway looks the cost up by the *response* model first — a `_comment`-free overlay is essential (correctly done) but there is no verification that a future Go model id isn't returned in a dated form.

**Fix:** allow a superset of rate fields (`RATE_FIELDS ⊆ rates`) while still requiring the three mandatory ones, and reject unknown *model-level* keys only if you actually want that.

### F14 — `low`: untrusted agent output is written straight to the operator's terminal

**Location:** `bin/agentctl:424` (`attach`), `bin/agentctl:441` (`run`)

```
424:  exec docker exec -it -e "TERM=$term" "pi-$1" tmux attach -t main
441:  exec docker exec -i "pi-$name" agentplane-pi "${mode[@]}"
```

ADR 0013 reasons carefully about pulled archives being untrusted (no `git` in them, unpack into an empty dir), but `attach` and `run` hand a prompt-injectable agent a raw terminal: OSC 52 clipboard writes, title/`OSC 0` spoofing, DSR replies and full-screen overwrites all reach the operator's emulator directly from the sandboxed process. `run` also mixes agent output into a shell pipeline that the operator will likely parse.

**Fix:** note the risk in ADR 0013/0012 and default `run` to a file or `--json`; for `attach`, consider a terminal that ignores OSC 52 (or document the requirement).

### F15 — `low`: `spawn`'s half-state message is the only cleanup, and a failed reload can leave the key registered

**Location:** `bin/agentctl:323-324`, `362`, `394-404`

`spawn_failed` only prints advice; `mv "$dir/token.new" "$dir/token"` (`:394`) happens before `apply_gateway_config` (`:395`), so a failure there leaves `token` present with no container. That is recoverable via `agentctl destroy` (which does work for that shape — I checked the `-O`/`agent_wipe` branches), but `spawn` will refuse to retry (`:334` "agent $name already exists"), and if the gateway reload timed out the key may or may not be registered. An `ERR` trap that writes the token back to `token.new` on failure would make the retry path obvious.

## 3. Doc/code inconsistencies

* **`host/firewall/README.md:6`** — "**Status: not yet run.**" while `host/firewall/web-firewall.sh:4` says "verified on the host 2026-12-09" and `docs/architecture.md` §5 item 11 records 19/19 + 23/23 passing runs. The README is stale in the most alarming direction.
* **`docs/architecture.md` §5 Phase 3** container flags list `--restart unless-stopped` and `--dns <resolver-ip>`; `bin/agentctl` uses neither (systemd instead of restart policies, ADR 0010; a mounted `resolv.conf` instead of `--dns`, `:346-355`).
* **`docs/architecture.md` §3** and table §4 (`http_request, file_download | web: keep`) vs `profiles/web.yaml` `disabled: [browser, file_download]` and the web template's `[tools] optional`, which never grants `file_download`.
* **ADR 0008** — "the Telegram token and `SESSION_KEY` come from a **root-only env-file**"; **ADR 0010** — "passed through `agentctl`'s environment (`-e NAME`), never … in another file". ADR 0010 supersedes 0008 but 0008 was not amended, and neither matches reality exactly (see F10: the token *is* persisted in Docker's container config).
* **ADR 0013** — "site config … is included in `agentctl backup`" (ADR 0006 too), but `backup`/`restore` are `not_yet` (`bin/agentctl:520`), and `README.md`'s install steps tell the operator to run `agentctl restore <backup.tar>`. `site.example/site.env:24 AGENTS="assistant:web"` is dead config — nothing reads it.
* **`docs/architecture.md:16`** and Phase 2 claim a per-agent MCP tool allowlist; `render.py:208` hardcodes `[]` (allow-all). The `TODO` in `config.template.yaml:108` says the CEL variable is unconfirmed, but the *effect* of `[]` is not a TODO — it is written down in agentgateway's docs.
* **`host/firewall/web-firewall.sh:11`** claims `--sysctl net.ipv6.conf.all.disable_ipv6=1` on agents; not applied anywhere (F11).
* `docs/architecture.md` §8 still lists "Respawn `assistant` to pick up full autonomy" as open while ADR 0011 is accepted — consistent, just noting the live `assistant` is running `supervised` (ADR 0011 consequences) and there is no re-render path.
* `bin/agentctl:47` usage text advertises `stats`, `backup`, `restore`, `kill-all` and `:520` maps them to `not_yet` — honest, but the `usage` output and `README.md` table give different impressions of what `kill-all` is (the documented mitigation for §7 risks does not exist yet).

## 4. Things done well (keep these)

* **Input validation is real.** `agentctl` is genuinely argument-safe: names/profiles are `^[a-z][a-z0-9-]{0,30}$`, `render.py` pattern-checks *every* substituted value (`MEMORY_RE`, `MODEL_RE`, `TOKEN_RE`, `TELEGRAM_ID_RE`, `PRICE_RE`) and refuses leftover `${…}` placeholders, no `eval` anywhere, `load_profile` parses with `read`/`printf -v`, and nothing but fixed flags and a validated name reaches `docker`. This is the hardest part to get right in bash and it was done.
* **The firewall's trust model** is documented *and* implemented: no rule trusts a source address, every `ACCEPT` is destination- or conntrack-keyed, `RETURN`-vs-`ACCEPT` is explained, `icc=false` interaction is understood, the fixed IPs are proved to be outside the dynamic range (`check_net`), and the resolver/gateway egress exceptions are minimal. DNS-rebinding and same-bridge lateral movement are both closed.
* **Gateway config rendering** — JSON-as-YAML-flow, no template quoting rules, comment lines excluded from placeholder substitution, exactly-one-placeholder enforcement, and a *validation container with `--network none`* before the live config is replaced.
* **Two guards against silently-degraded agent configs**: `zeroclaw config list` warning scan and `pi --list-models` check, both run in the real mount layout. Catching "resets a malformed section to defaults with exit 0" is exactly the right instinct.
* **No secrets in the repo or in images** (I checked the full history), `secrets/claude/` is never mounted into the gateway, the Claude token path is actually refused until the image can hold it, and the H1/H5 review findings were folded in with the reasoning kept in the code comments.
* **The ADRs are honest about what is unverified**, with a "how to check it" for each — that is why this review could be specific instead of speculative.

## 5. Not checked

* Could not run `docker`, `systemd`, `sudo`, `runsc` or `install.sh`, and could not execute `bin/render.py` (this container has no PyYAML — which is how I found F4). No `shellcheck`.
* Could not execute the pinned binaries (`zeroclaw v0.9.0`, `pi 1.10.0`, `agentgateway v1.8.1`, `blocky v0.38.0`), so their runtime behaviours are taken from the repo's Phase 0 notes: `--validate-only`, the "malformed section resets with exit 0" behaviour, `runsc` port-53 sysctl support, gVisor host-vs-sandbox file-change notification, and whether hosts reach the gateway's admin port.
* Verified against upstream: agentgateway 1.8 docs for budget shape, `allowedModels`, `modelCatalog`/`inline` overlays, rate fields, path normalization, **HTTP authorization semantics (F2)**, and admin-loopback default; `systemd.unit(5)` for `Wants=` semantics (F1); the gVisor apt install page for the `release` channel (F5). Treat fetched pages as reference only.
* Not verified: Docker's `--ip-range` bridge-gateway behaviour (`.128`), `docker info --format '{{.FirewallBackend.Driver}}'` on the host's Docker version, and whether the upstream agentgateway version really exposes `mcp.tool.arguments` / `frontendPolicies.accessLog.add` exactly as the template assumes.
* Not verified: the pinned checksums in `versions.env`, and the release assets those versions name.
* I read `docs/phase0/` only to compare the rendered gateway/firewall drafts with the live versions; I did not audit the mock servers.
