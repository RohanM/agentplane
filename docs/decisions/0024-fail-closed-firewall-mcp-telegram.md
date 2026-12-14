# 0024: Fail closed: firewall dependency, MCP default deny, Telegram route auth

Date: 2026-12-14 · Status: proposed (built and checked off the host; not yet run on the host). Fixes review
findings F1–F3 (`docs/reviews/2026-12-13-pi-reviewer.md`, written at `ab9833f`). **Amends 0010** (units
`Require=` the firewall) **and 0016** (the firewall part of the agent units' dependencies).

## F1: units started without the firewall

### Context
The gateway, resolver and agent units only `Wants=` `agentplane-firewall.service`. A `Wants=` dependency
that fails to start doesn't stop the units that want it (`systemd.unit(5)`). So if the firewall script
failed, for example at boot because dockerd hadn't brought `br-ap-web` up yet, `web` agents started with no
`DOCKER-USER` filter: the LAN and the host were open to them. (Still true after ADR 0016, which changed only
the gateway dependency; the review's quote of `Requires=agentplane-gateway.service` is outdated.)

Worse, the script rebuilt its chains in place: `iptables -F`, then one `iptables -A` at a time. Any
failure part way through left an empty or partial chain behind the existing jump, and every re-run had a
short window with no rules.

### Decision
- The gateway, resolver, `agent@` and `pi@` units **`Require=`** the firewall unit, still ordered `After=`
  it. If the firewall fails to start, they don't start.
- Each of them also runs **`ExecStartPre=+web-firewall.sh --check`** (as root, through the `+` prefix). The
  check passes only if the jumps into our chains are there, the ip6tables drops are there, and
  `iptables -S` of our four chains equals the record the last successful apply wrote to
  `/run/agentplane-firewall.rules`. That catches rules that vanished while the oneshot unit still shows
  `active`: a flush by hand, another tool, a Docker change. The record is on `/run`, so after a reboot
  nothing passes the check until the firewall unit has run.
- **Atomic apply.** The script writes all four chains and any missing jumps as one `iptables-restore -w
  --noflush` input. Declaring a chain in `--noflush` mode empties it inside the same commit (iptables
  1.8.10: `nft_chain_restore` in `iptables/nft.c`; `iptables-restore.c` for legacy), so the commit swaps
  old rules for new in one step. If anything fails, nothing changes. The ip6tables drops stay single
  `-C`/`-I` inserts: they are never flushed.
- At boot the script **waits up to 60 seconds** for the bridges, instead of failing at once.
- The firewall unit gets **`ExecReload=`** (the same script). `systemctl reload agentplane-firewall`
  re-applies the rules without touching the units that require it.
- `--dry-run` validates site.env and prints the restore input, for review and tests.

### Consequences
- **Stopping or restarting the firewall unit stops or restarts the gateway, resolver and every agent**
  (`Requires=` passes explicit stops and restarts on). Use `reload` to re-apply. `install.sh` runs the
  script directly, which changes nothing for the units. A Docker restart restarted them all before this
  change too (they `Require=` docker.service, and the firewall is `PartOf=` it).
- If the firewall fails, the plane stays down until it's fixed: that is the point. Units whose start
  failed on the dependency aren't retried. After fixing:
  `sudo systemctl start agentplane-firewall && sudo systemctl start multi-user.target`
  (starts every enabled unit that isn't running). A failing `--check` is retried by `Restart=on-failure`
  every 10s. **TODO:** confirm both on the host (`systemctl stop agentplane-firewall`, then the above).
- `--check` sees only our chains and jumps, not their position: a rule another tool inserts above our jump
  in `DOCKER-USER` isn't caught. Docker itself never adds rules to `DOCKER-USER`.
- **TODO (on the host):** re-run the firewall check (`git show 114da14:tests/firewall-check.sh`), run the
  script twice and confirm `iptables -S AP-WEB-EGRESS` lists each rule once, and test a reboot
  (`journalctl -b -u agentplane-firewall` shows "firewall applied"; the agents came up after it).

## F2: the MCP tool allowlist rendered as allow-all

### Context
`render.py` rendered the gateway's `mcpAuthorization.rules` as `[]`. In agentgateway v1.8.1 no rules means
every request is allowed: `McpAuthorizationSet::validate` returns true when there are no rules
(`crates/agentgateway/src/mcp/rbac.rs`, test `test_mcp_authorization_empty_rules_short_circuits`), and
`RuleSets::validate` (`src/http/authorization.rs`) allows when no rules exist, and denies only when allow
rules exist and none matches. `mcp.targets` is still empty, so nothing is exposed today, but the first MCP
backend would have been open to every agent's key, with no change that looks security-relevant.

### Decision
- `render.py` renders `rules: ["false"]`: one allow rule that never matches, so the default is deny-all.
  Per-agent allow rules from a profile's `mcp_tools` will be added next to it, never replacing it.
- `render.py` still refuses profiles with `mcp_tools` until MCP backends exist.

### Consequences
- **Checked 2026-12-14** with the pinned binary and a one-tool stdio test target: with `[]` an agent's key
  lists and calls the tool; with `["false"]` `tools/list` is empty and `tools/call` fails ("unknown
  resource"); with `["false", 'apiKey.user == "assistant" && mcp.tool.name == "echo"']` only `assistant`
  sees and calls it. That settles the template's old TODO on the CEL variable: `apiKey.user`.
- Adding a backend now needs allow rules too, or no agent can use it. That's the intended failure.
- **TODO:** with several targets, tool names get the target's prefix; check what `mcp.tool.name` holds then.
