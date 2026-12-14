# 0031: Host smoke tests, `tests/smoke.sh`

Date: 2026-12-14 · Status: proposed (written and shellchecked off the host; not yet run on the host).
Plan step 3 (docs/plans/self-hosting-mvp.md). **Amends 0022** (the smoke tests and the helper containers'
limits) and replaces the temporary `git show 114da14:tests/firewall-check.sh`.

## Context
`tests/run.sh` (ADR 0022) runs anywhere, with stubs. What it can't check needs root, Docker and gVisor:
the firewall against the real gateway and resolver, the containers agentctl actually made, the DNS log,
the gateway's 401s, and the "Not yet run on the host" lists of ADRs 0016–0027. The host is live: the
checks must not break what runs there.

## Decision
- **`sudo tests/smoke.sh [test...]`, run by the operator as root, from the clone.** Root because it
  reads iptables, the secret files and the DNS log, and starts containers. It tests what is installed
  (`/opt/agentplane`, `/etc/agentplane`, the running containers), and notes when the clone differs.
  `install.sh` no longer copies `tests/` (or `.claude/`) to `/opt/agentplane` (quiz A10).
- **Safe by default.** The default tests (`host`, `hardening`, `secrets`, `sandbox`, `network-web`,
  `network-sealed`, `dns-log`, `gateway-auth`) only read state and start throwaway containers of their own.
  They never stop, restart or `docker exec` into an agent, the gateway or the resolver.
  - Probe containers have the agents' flags (runsc, read-only, cap-drop ALL, no-new-privileges, uid
    10001, memory and pids limits), are named `ap-smoke-<run>-*` with the label `agentplane.smoke=<run>`
    (not `agentplane=1`, so agentctl doesn't list them), and are removed on exit, as is the probe image
    (`BASE_IMAGE` + python3) if this run built it (`--keep-image` keeps it).
  - A TCP listener on the host's own IPv4 addresses, on a free port, for the length of the network
    tests: the target that agents must not reach. A "blocked" check counts only after a control from the
    host reached the same target; otherwise it's SKIP.
- **Opt-in tests**, run only when named: `scratch-agent` (spawn and destroy `smoke-<id>`, default
  `pi-sealed`: two hot reloads of the gateway, no restarts), `gateway-swap` (`agentctl up gateway`:
  the gateway restarts), `firewall-reload`, and `kill-all`, which also needs `--allow-kill-all`. kill-all
  SIGKILLs every agent; after `resume` the test recreates the agents that were running (`--no-recreate`
  leaves them stopped, as `resume` itself does). If it stops part-way, the kill switch stays set and the
  script says so: it never lifts it on its own.
- **Secrets are never printed.** Values are compared in memory or through a root-only pattern file
  (`grep -f`, not argv); tokens reach probe containers by name (`-e NAME`); only the names of what matched
  are shown. Inspect output is read field by field (`docker inspect -f`), never whole (the gateway's
  environment holds the Telegram token, ADR 0027 F10). `grep -r` doesn't follow an agent's symlinks.
- **Valid-key checks cost nothing:** a scratch agent's key with a model outside its `allowedModels`
  must get 403 from the gateway (auth passed, no upstream call), and 401 after `destroy`.
- **Helper containers get limits** (open question 17): `HELPER_LIMITS` (256 MiB, 256 pids, the
  gateway's own) on `agent_chown`, `agent_wipe` and the gateway's and resolver's validation runs; the
  agent config checks keep the agent's limits. `tests/run.sh` now requires `--memory` and `--pids-limit`
  on every `docker run`.

## Covered, and not
From the ADRs' host lists: 0020/0021 none (they need a pi agent and a bundle: by hand); 0023's kill-all
list (opt-in); 0024's firewall check, rules applied once, the firewall `--check`; 0027's runsc pin and
hold, `up gateway` with agents running (opt-in), destroy revokes (opt-in); 0010/0016's unit and infra
state; the old firewall check, against the live gateway and resolver. Still by hand: a reboot, a Docker
restart, `systemctl stop agentplane-firewall` (all bounce or stop every agent), the strace check (F9),
the runsc IPv6 sysctl (F11), the image builds of 0021, `agentctl run` on a real agent, Telegram, Claude,
bundles, and `install.sh --check` changing nothing (rsync always reports itself).

## Consequences
- After every deploy: `sudo tests/smoke.sh`. After a firewall or gateway change, also the opt-in test
  for it.
- `TODO` (the first run on the host verifies the script itself):
  - the probe image builds from `BASE_IMAGE` (needs the network at build time);
  - `dmesg` exists in the image and shows gVisor; `/proc/self/status` shows `NoNewPrivs` under gVisor
    (otherwise those checks SKIP);
  - the gateway's non-route ports (4101 for notify, 15000, 15020, 15021) answer the host, so their blocked checks aren't
    all SKIP;
  - blocky writes a query to its CSV log within 30 s;
  - `:3000` answers 401 on `/mcp` without a key (strict apiKey on any path, assumed);
  - a key with a disallowed model gets 403, not a call upstream (verified against mocks only, 2026-12-09);
  - 256 MiB and 256 pids are enough for `agent_wipe` of a large workspace and for `agentgateway
    --validate-only`.
