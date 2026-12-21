# trellis

A small, self-hosted plane for sandboxed agents on one Linux host. Disposable, sandboxed AI agents
([ZeroClaw](https://github.com/zeroclaw-labs/zeroclaw) and [pi](https://pi.dev/)) run in gVisor containers,
fully autonomous inside the sandbox (ADR 0011). They hold **no service
secrets**: a single gateway ([agentgateway](https://github.com/agentgateway/agentgateway)) injects
credentials, enforces per-agent allowlists and budgets, and logs every call. That includes Claude, which
runs as the unmodified Claude Code CLI on the operator's subscription: a Claude-enabled agent holds only a
placeholder, and the gateway adds the operator's subscription token on its Anthropic route (ADR 0009, 0034).

Inspired by Nate Berkopec's *agent plane* ([the blog post](https://www.speedshop.co/blog/cybersecurity-and-ai/),
[the repo](https://github.com/speedshop/agent-plane)): trellis began as an implementation of that idea, and
was called agentplane until 2026-12-20 (ADR 0038).

> Status: **running**; what has run on the host is [below](#on-the-host). Roadmap: `docs/architecture.md` §5.
> Unverified items are marked `TODO`.

## On the host

Everything on `main` is built and passes `tests/run.sh` off the host. This table is the one place that says
what has also run on the host; ADR status lines don't. Update it after a deploy or a host check. Each ADR's
"not yet run on the host" list says what to check.

| What (ADR) | On the host |
|---|---|
| Host setup, gateway, resolver, firewall, units (0001–0008, 0010, 0016) | Live since 2026-12-13 (firewall since 2026-12-09, Docker restart included). Not yet: a reboot, IPv6, Telegram file uploads (`docs/architecture.md` §5 items 11, 13). |
| ZeroClaw `assistant` on `web`, USD budgets, `ps` (0011, 0014, 0015) | Live since 2026-12-13. `TODO`: confirm `recreate assistant` has run, for full autonomy (0011). |
| pi agents (0012) | Live since 2026-12-13. |
| `pi-claude` on the operator's token, `recreate` (0009, 0017, 0019) | `spawn`, `run` and `recreate` run 2026-12-16 (operator). Not yet: revoking a token, Claude Code pinning. |
| The Claude token in the gateway, agents on a placeholder (0034) | Not yet run: `up gateway`, `recreate` each Claude agent, `smoke.sh secrets claude-live`, then rotate the token. |
| pstack, todo and in-container subagents for every pi agent (0035) | Not yet run: rebuild the pi image, `recreate` each pi agent, the host checks in ADR 0035. |
| `push`/`pull` (0013); bundles, pi-dev, kill-all, fail-closed units, F4–F15, notify, review and merge, smoke tests, skills (0020, 0021, 0023–0031, 0033) | Not yet run. |
| Persistent home (0018) | Proposed; not built. |
| Grants, owners, `--as` (0032 step 2); pi's MCP client, the orchestrate skill (0032 step 5) | The skill has merged PRs #1 and #3 (2026-12-19, 2026-12-20). Not yet: the other `TODO`s in ADR 0032's "Built: step 5". |
| The broker: agents' lifecycle tools through the gateway (0032 step 3) | Not yet run: `install.sh`, `trellis reload`, then the `TODO`s in ADR 0032's "The broker". |
| GitHub through the gateway: git and gh with stand-in tokens, the App's token in the gateway (0032 step 4) | Not yet run: the GitHub App and rulesets, `install.sh`, `up gateway`, `github-token`, `recreate` pi-lead, then the `TODO`s in ADR 0032's "GitHub through the gateway". |

To bring the host up to `main`, stopping at the first failure: `tests/run.sh`; `sudo ./install.sh --check`,
then `sudo ./install.sh` (it moves runsc to the pinned version, applies the atomic firewall and installs the
units that require it; a second `--check` changes nothing); `sudo -u trellis trellis up` (the gateway is
swapped while agents keep running, ADR 0027); `trellis recreate` each agent (`assistant` gets its Telegram
key, ADR 0024); `sudo tests/smoke.sh` (ADR 0031). Then a first issue through `pi-lead` ("Agents working an issue"
below).

## Requirements

- One Linux host: Ubuntu 24.04 (x86_64) with systemd, `sudo`, and Docker installed and running.
- The host tools `install.sh` preflights (`docker`, `python3`, `rsync`, `visudo`, `iptables`, `ip6tables`,
  `curl`, `gpg`, `flock`, `timeout`, `systemctl`, `apt-get`, `dpkg`, ...). It installs `python3-yaml` if missing.
- Outbound internet access from the host for pinned downloads (gVisor, release binaries, base images).
- A Telegram bot token and an OpenCode Go key; a Claude subscription only for Claude-enabled agents
  (ADR 0009). Secrets go in `/etc/trellis/secrets/`, never in this repo.
- Roughly 1–2 GB of usable RAM plus room for the agents you run (estimates in
  [`docs/architecture.md`](docs/architecture.md) §6).

## Layout

| Path | What |
|---|---|
| `versions.env` | Every pinned version and checksum. Updates are deliberate PRs. |
| `install.sh` / `uninstall.sh` | Idempotent host setup (gVisor, the `trellis` and `trellis-broker` users, networks, firewall, units, sudoers). |
| `bin/trellis` | The only interface to the stack: `status`, `ps`, `up`, `down`, `reload`, `logs`, `diag`, `spawn`, `recreate`, `destroy`, `principal`, `attach`, `run`, `push`, `pull`, `bundle-in`, `bundle-out`, `kill-all`, `resume`, `notify`, `github-token`. |
| `lib/trellis/` | trellis's code by area (common, gateway, resolver, agents, lifecycle, workspace, bundle, killswitch, commands, notify, policy, github), sourced from the installed copy. `shellcheck -x bin/trellis` checks it all. |
| `bin/agent-fetch` | Run by you, in your clone: fetch an agent's branches (`trellis bundle-out`), checked, into `refs/agents/<agent>/*` (ADR 0020). |
| `bin/claude-token` | Run by you: mint the operator's Claude Code token (`claude setup-token`) and store it for the gateway (ADR 0017, 0034). |
| `bin/broker.py` | The broker (ADR 0032): a host service offering agents lifecycle MCP tools through the gateway, each call a `trellis --as <agent>` call. |
| `host/` | systemd units, sudoers drop-in, firewall rules. |
| `gateway/` | agentgateway config template. |
| `resolver/` | DNS resolver (query logging) for `web`-mode agents. |
| `images/zeroclaw/` | ZeroClaw agent image (checksum-verified release binary). |
| `images/pi/` | pi agent image (npm lockfile-pinned, ADR 0012), and its skill library (`skills/`, ADR 0033): `orchestrate`, an issue to a merged pull request (ADR 0032). Every pi agent also gets pstack (`pstack/`, `bin/vendor-pstack`), a todo tool and pi's own subagents in its container (ADR 0035). |
| `profiles/` | Agent profiles: kind (`zeroclaw`/`pi`), network mode (`web`/`sealed`), models, budget, skills (`PROFILE_KEYS` in `bin/render.py` lists every key; any other is refused). `pi-claude`: pi on Claude via the operator's subscription (ADR 0017). `pi-dev`: pi developing trellis (ADR 0021, `docs/sandbox-dev.md`). `gardener`: a Tendril gardener on Claude Opus, up to 5 sprouts (ADR 0043). `tendril`: the grants of Tendril's principal (ADR 0040). |
| `site.example/` | Template for host-specific config. Copy it to `site/` (gitignored), or keep it elsewhere and pass `--site`. |
| `tests/` | `tests/run.sh`: the offline suite, no docker or sudo (ADR 0022). `sudo tests/smoke.sh`: host smoke tests against the live install (ADR 0031). Run from the clone: `install.sh` doesn't copy `tests/`. |
| `docs/` | Architecture, decision records (`docs/decisions/`), and the [publishing checklist](docs/publishing.md). |

## What lives where

| Ingredient | Location | In this repo? |
|---|---|---|
| Code and templates | this repo | yes |
| Site config (Telegram ID, agents, subnets) | `site/` in your clone (gitignored), or a separate private repo | no |
| Secrets (OpenCode Go key, bot token, the operator's Claude token) | `/etc/trellis/secrets/` on the host, backed up in a password manager | **never** |
| State (workspaces, memory, logs) | `/var/lib/trellis`, `/var/log/trellis` | no (backups) |

## Install / reinstall

```sh
git clone <this repo> && cd trellis
mkdir -p site && cp site.example/site.env site/ && $EDITOR site/site.env
sudo ./install.sh --check   # show what would change (uses ./site; or pass --site DIR)
sudo ./install.sh
# put secrets in /etc/trellis/secrets/ (see site.example/secrets.README)
sudo -u trellis trellis up
sudo tests/smoke.sh               # host smoke tests (safe on a live plane; --list)
# when rebuilding: restore /var/lib/trellis from your own backup (trellis makes none)
```

Uninstall: `sudo ./uninstall.sh` (keeps `/var/lib/trellis` unless you pass `--purge`).

## Agents working an issue

A `pi-lead` agent takes an issue to a merged pull request on GitHub with its `orchestrate` skill (ADR
0032): a `pi-dev` implementer writes it, a Claude reviewer (`pi-claude`) checks it, and `pi-lead` merges
the reviewed commit once the repo's required checks pass. It needs the git route set up (ADR 0032, "The
operator's part") and the repo in its git grant.

```sh
sudo -u trellis trellis spawn pi-lead lead
$EDITOR issue.md    # first line: /skill:orchestrate <owner>/<repo>; then the issue's title and description
sudo -u trellis trellis run lead < issue.md    # until the outcome; you also get it on Telegram
```

The first line must be `/skill:orchestrate <owner>/<repo>`: without it, `pi-lead` reads the issue as an
ordinary prompt and doesn't run the skill. Below it: the issue's title, then its description. The run
prints the outcome (`merged`, `not merged (<reason>)` or `failed (<step>)`), the pull request and the
branch (`agents/lead/<slug>`). Once the implementer has committed, work that isn't merged is pushed
there too.

## Security model (short)

- **Agents:** run under `runsc`, with a read-only rootfs, `cap-drop ALL`, non-root, memory and pids limits, and only their own workspace mounted. They never get the Docker socket.
- **`web` mode:** internet egress, with LAN, host and metadata ranges firewalled and DNS logged.
- **`sealed` mode:** no egress; everything goes through the gateway.
- **`trellis` user:** the only account in the `docker` group. Humans use `sudo -u trellis trellis`.

See [`docs/architecture.md`](docs/architecture.md), [`docs/decisions/`](docs/decisions/) and
[`docs/publishing.md`](docs/publishing.md).

## License

TODO: the operator must choose a licence and add a `LICENSE` file before this repository is published
(see [`docs/publishing.md`](docs/publishing.md)).
