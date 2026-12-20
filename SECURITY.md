# Security

The threat model for agentplane as built: what it protects, from whom, what it trusts, and what it
promises. It covers one Linux host run by one operator. Structure after
[speedshop/agent-plane's SECURITY.md](https://github.com/speedshop/agent-plane/blob/main/SECURITY.md); the
content is ours.

Each claim cites the ADR that decided it. **Built** means it's in the code and tested off the host (ADR
0022); each ADR's status line says whether it has also run on the host. **Planned** means it isn't built.
Unverified items are marked `TODO`, as everywhere in this repo.

Reporting a vulnerability: `TODO` (the operator chooses a contact before publishing; `docs/publishing.md`).

## Assumptions
- **Every agent is hostile.** Any agent may be prompt-injected or misaligned at any time, and keeps trying
  after it's refused. Agents run fully autonomous inside the sandbox, with no approval prompts and no
  in-agent allowlists (ADR 0011). Instructions to an agent are never a control.
- **Everything in a sandbox is hostile:** the repos it works on, their dependencies, what it installs, and
  pi extensions and skills, which run with the agent's full permissions (ADR 0012, 0033).
- **Claude Code is trusted code running hostile instructions.** It's the unmodified binary, pinned by
  version and checksum (ADR 0009, 0017). It runs inside the sandbox, so it is no more trusted than the
  sandbox.
- **One operator,** who is trusted, holds sudo, and makes every privileged change (ADR 0002).
- **The host is trusted:** its kernel, Docker, gVisor and systemd. agentplane doesn't defend against a
  compromised host.

## Assets
In order of value:
1. The host and the operator's LAN.
2. Credentials: the OpenCode Go key, the Telegram bot token, the operator's Claude subscription token, the
   per-agent gateway tokens, the gateway's notify key (ADR 0006, 0034, 0029).
3. The operator's git repos (`main` in their clone), which agent work is merged into (ADR 0020, 0030).
4. Spend: OpenCode Go credit and the Claude subscription's plan limits (ADR 0015, 0009).
5. Agent workspaces and conversation data, under `/var/lib/agentplane/agents/`.
6. The host's network reputation (its public IP).

## Trust
- **The operator** and their account. They run `install.sh`, `bin/claude-token` and `bin/agent-fetch`
  as themselves, and everything else through `sudo -u agentplane agentctl` (ADR 0002, 0017, 0020).
- **`agentctl` and `render.py`**, root-owned, installed to `/usr/local/sbin` and `/opt/agentplane`. They
  take only fixed subcommands and validated names, never free-form docker arguments (ADR 0002).
- **The `agentplane` user**, the only account in the `docker` group, which makes it effectively root.
  Only systemd units and `agentctl` run as it (architecture.md §7). Its sudo rights are limited to
  enabling and disabling agentplane's own units (`host/sudoers.d/agentplane`).
- **The gateway** (agentgateway, pinned, ADR 0003). It holds every secret, the Claude token included
  (ADR 0034), checks every agent's key, model, tool and route, and logs each call. Its compromise exposes
  those secrets.
- **The broker** (`bin/broker.py`, ADR 0032), a host service under its own user, outside the docker and
  agentplane groups. It takes the calling agent's name from a header only the gateway sets, and may run
  only `agentctl --as <agent>` with the lifecycle subcommands (sudoers). Its compromise lets an attacker act
  as any agent, within that agent's grants.
- **The firewall** (`host/firewall/web-firewall.sh`) is the LAN boundary for `web` agents (ADR 0004,
  0024).
- **gVisor** is the isolation boundary between agents and the host (ADR 0001).
- **Pinned upstreams** (`versions.env`): ZeroClaw, agentgateway, blocky, gVisor, the base image, Node
  packages by lockfile, Claude Code (ADR 0012, 0017, 0027 F5). A malicious release of one of them is
  trusted as far as its role.
- **Not trusted:** agents, their workspaces and output (bundles, `pull` archives, `run` output), and
  anything they fetch.

## Threats
- **A prompt-injected or misaligned agent**, steered by fetched pages, search results, repo content or
  messages. The primary threat (architecture.md §7).
- **Malicious code in a sandbox:** a dependency or installer the agent runs (`pip install`, `curl | sh` in
  `web` mode).
- **An agent attacking the host or the LAN:** a sandbox escape, or network reach to the host, LAN or cloud
  metadata.
- **An agent attacking other agents** over the shared bridge, or through the gateway with another agent's
  identity.
- **Credential theft:** an agent reading a secret and sending it out.
- **Runaway spend:** a loop that burns credit or subscription limits.
- **An agent attacking the operator** through what it hands back: git bundles, archives, terminal output.
- **A misconfigured plane:** a failed firewall, an allow-all policy, a half-applied config.
- **Supply chain:** a compromised upstream release, or a floating version.

## Promises
Each holds while the trusted components above hold, unless it says otherwise.

### Secrets
1. **No real secret is in this repo or in an agent image.** Secrets live only in
   `/etc/agentplane/secrets/` (root:agentplane, 0640), and are mounted into the gateway alone (ADR 0006,
   0008). Built.
2. **An agent holds only its own gateway token.** A Claude-enabled agent's `CLAUDE_CODE_OAUTH_TOKEN` is a
   placeholder from the pi image; the gateway adds the operator's subscription token on the `claude-*`
   route (ADR 0034; terms decision made by the operator 2026-12-18). Built 2026-12-19; not yet run on the
   host (until then, running Claude agents still hold the real token: recreate them, then rotate it).
3. **Agents never see the Telegram bot token or the OpenCode Go key.** The gateway injects them; agents use
   a dummy bot token and their own key (ADR 0007, 0003). Built; live since 2026-12-13. Nor a GitHub
   credential: an agent with a git grant uses its own gateway token as a stand-in, and the gateway swaps in
   the GitHub App's installation token, which lasts an hour and lives only in the gateway's tmpfs. agentctl
   mints it on the host from the App's key, which is mounted nowhere (ADR 0032 step 4). Built 2026-12-19; not
   yet run on the host.
4. **No Anthropic API key exists anywhere,** and the gateway adds the subscription token only to requests
   on its Anthropic route from Claude-enabled agents' keys, meant for the unmodified Claude Code binary
   (ADR 0009, 0034). Built. The route's `claude-cli/` user-agent rule is hygiene: an agent's other clients
   could send it too (accepted risks).
5. **A secret never appears in a command line** (`docker -e NAME`, `sudo tee`). Docker does keep the
   gateway's env vars in its container config, readable by the docker group, which is `agentplane` alone
   and can read the secret files anyway (ADR 0027 F10, accepted).

### Identity, allowlists and spend
6. **Each agent has its own gateway token.** The gateway refuses a missing or wrong key (401), and
   attributes every call to the agent in its log (ADR 0003). Built; live.
7. **An agent reaches only the models its profile names** (`allowedModels`, 403 otherwise), and Claude only
   if its profile enables Claude Code and the gateway has the token (ADR 0009, 0017, 0034). Built.
8. **MCP is default deny:** a tool is reachable only if a rule names it for that agent (ADR 0024 F2). The
   one exception is the broker's lifecycle tools, offered to every agent; `agentctl` refuses what the
   agent's grants don't allow (ADR 0032). Built; the broker not yet run on the host.
9. **Only Telegram-enabled agents can use the Telegram route,** and only the bot methods on its list; no
   webhook or bot-settings changes (ADR 0024 F3, 0007). Built.
10. **Each agent has a daily USD budget and a token backstop;** the gateway refuses calls once either is
    spent (ADR 0015). Built; live. One call can overshoot, since it's charged after the response. Claude
    is bounded by the subscription's plan limits, not by the budget alone (ADR 0009, 0017).
11. **Destroying an agent revokes its key** before its token file is deleted, and says so if it can't
    confirm (ADR 0027 F7). Built.

### Isolation
12. **Every agent container** runs under gVisor (`runsc`), with a read-only rootfs, `--cap-drop ALL`,
    `no-new-privileges`, uid 10001, and memory and pids limits (ADR 0001, `CLAUDE.md`). Built; checked by
    `tests/smoke.sh hardening` (ADR 0031).
13. **No container ever gets the Docker socket,** `/etc/agentplane`, or anything from the operator's home
    (architecture.md Phase 3, `CLAUDE.md`). Built.
14. **An agent mounts only its own workspace and state** (ADR 0001, architecture.md Phase 3). Built.
15. **Agents drive the plane only as their grants allow.** The operator, through `agentctl`, can do
    anything (ADR 0002). An agent can spawn, run and destroy agents only through the broker's tools, as its
    grants allow, with no escalation past its own profile; `agentctl --as` checks every call (ADR 0032).
    Built; not yet run on the host.

### Network
16. **`sealed` agents reach only the gateway** (`--internal` network, ADR 0004). Built.
17. **`web` agents reach the internet but not the host, the LAN, link-local or metadata addresses, CGNAT,
    ULA, other agents, or outside DNS** (DOCKER-USER firewall, ADR 0004). Built; tested on the host
    2026-12-09 (architecture.md Phase 0 item 11). `TODO`: reboot and IPv6 (architecture.md item 11).
18. **The plane fails closed without its firewall:** the gateway, resolver and agent units require it and
    check the live rules before each start; the rules are applied atomically (ADR 0024 F1). Built.
19. **The gateway publishes no host ports;** its admin and metrics listen on loopback only (ADR 0003,
    architecture.md §3). Built.
20. **Each agent can reach only the gateway ports it uses** (3000, 4000, 4100, 4200; the notify port 4101 is
    agentctl's alone, ADR 0029). Built. On 4200 (GitHub) only agents with a git grant hold a key, and each
    may make only the requests its level allows on its granted repos (ADR 0032 step 4).

### The operator's side
21. **Agent work comes back as data, never as a repo.** `bin/agent-fetch` verifies and `fsck`s a bundle in a
    scratch repo, then fetches it into quarantine refs (`refs/agents/<agent>/*`), never `refs/heads`
    (ADR 0020). Built.
22. **Nothing merges into `main` without passing checks and review** (ADR 0030, 0032). Built: the
    `orchestrate` skill merges only the commit its reviewer approved, through a pull request, once the
    required `tests` check passes. The `main` ruleset requires the check. See the `merge` grant below
    for what the review is worth.
23. **Archives and bundles are unpacked inside the agent's own sandbox,** never by the host as
    `agentplane` (ADR 0013, 0020). Built.

### Response and audit
24. **`agentctl kill-all` stops every agent and the gateway,** sets a switch that survives reboots, and
    blocks spawns until `agentctl resume` (ADR 0023). Built; tested with stubs.
25. **Every LLM, MCP and Telegram call through the gateway is logged** with the agent's name (ADR 0003),
    and every DNS lookup from a `web` agent with its own IP (architecture.md Phase 0 item 11). Built. An
    agent can't change these logs: they're outside every agent mount.
26. **Everything is pinned** by version and checksum in `versions.env`; nothing uses `latest` (`CLAUDE.md`,
    ADR 0027 F5). Built.
27. **The host can be rebuilt** from this repo, the site config and the secrets (`install.sh`, idempotent,
    ADR 0006). Built. State (workspaces, gateway database) is not backed up by agentplane: back up
    `/var/lib/agentplane` yourself.

### Planned, not built
- GitHub's GraphQL API through the gateway (refused until then; stage 3 of the
  [plan](docs/plans/github-stand-in-tokens.md)).
- Gateway keys stored as hashes (`keyHash`; template TODO).
- Filtering terminal escapes from `agentctl run` output (ADR 0027 F14).

## Accepted risks
- **Exfiltration from `web` agents.** A `web` agent can send anything it can read (its workspace, its
  conversation) anywhere on the internet (architecture.md §7). Keep sensitive data in `sealed` agents.
- **The subscription through a Claude agent's key** (ADR 0034): any client in a Claude-enabled agent can
  use the operator's subscription through the gateway, within the agent's budget, until its key is revoked.
  It can't take the token away. How to revoke a `setup-token` token quickly is unknown (ADR 0009, `TODO`);
  every Claude agent held the token before ADR 0034, so rotate it once that runs on the host.
- **Exfiltration from `sealed` agents** through MCP fetch, once it exists, unless fetch is
  domain-allowlisted (architecture.md §7).
- **Spend overshoot:** budgets are charged after the response; the Claude subscription's limits may be
  reached, or draw enforcement, with several always-on Claude agents (ADR 0009, 0015).
- **gVisor escape.** Code that escapes the sandbox runs as uid 10001 on the host's Docker. No promise above
  survives it except those about secrets the agent never held.
- **`agentplane` is effectively root.** A bug in `agentctl` that lets argument injection through is a host
  compromise; hence fixed subcommands and validated names only (ADR 0002).
- **The gateway holds every secret**, the Claude token included (ADR 0034). Its compromise exposes them all.
- **A git grant's levels are coarse** (ADR 0032 step 4): `push` lets an agent push any branch GitHub's
  rulesets let the App push, and create or edit any pull request or comment on its repos; `read` lets it
  read anything in them through the REST API. Which branches it may push, and what may merge to `main`, are
  the rulesets' to enforce (ADR 0032, "The operator's part"), so they must be in place before any grant.
- **The `merge` grant merges any pull request whose checks pass** (ADR 0032, "Git and GitHub"). The rulesets
  require 0 approvals, and the gateway allows the merge call on any pull request in the repo, not only those
  from `agents/**` branches. So an agent holding it (only `pi-lead`) can merge anyone's open pull request
  once its required check passes. The orchestrate skill's `land` merges only its own `agents/<lead>/<slug>`
  pull request, but that's a skill's rule, which a prompt-injected agent ignores, not a control. And the
  required check runs `tests/run.sh` from the pull request itself, so a pull request can weaken or skip the
  tests that judge it. Only `.github/workflows/` is out of an agent's reach, because the App lacks the
  `workflows` permission. A merge to GitHub's `main` is only as good as the agent's own review. It reaches
  the operator's machine when they pull and run `install.sh`, so review what you pull.
- **Anything on `ap-mcp` can name any agent to the broker.** Only the gateway is attached there, and the
  firewall opens the broker's port to that bridge alone (ADR 0032). An MCP backend needs a network of its
  own, or the broker a backend key, before it is added.
- **Agents talk to each other** through anything both can reach (the internet in `web` mode, a shared MCP
  tool, the shared Telegram bot: ADR 0024's open question).
- **`agentctl attach` output can't be filtered:** tmux in the container is agent-controlled (ADR 0027 F14).
  Use a terminal that ignores dangerous escapes.
- **Writable agent state next to its config:** whether ZeroClaw or pi read another agent-writable file at
  startup is unverified (ADR 0027 F9, `TODO`).

## Out of scope
- A compromised host kernel, Docker, systemd, or the operator's own account.
- A malicious operator.
- Physical access to the host.
- Compromise of upstream providers (OpenCode Go, Anthropic, Telegram, GitHub) and what they see.
- Nation-state attackers.
