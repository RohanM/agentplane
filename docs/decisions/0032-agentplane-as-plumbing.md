# 0032: agentplane as plumbing: primitives and capabilities, with workflows in skills

Date: 2026-12-16 · Status: **accepted for steps 0–5** of the order of work (2026-12-19, with the decisions in
"Decisions for implementation" below); steps 0–5 **built** 2026-12-19, not yet run on the host
(docs/plans/adr0032-host-checks.md); messages and triggers stay proposed. **Amends 0028** (the
boundary becomes platform vs skills). **Reframes 0026 and 0030**: orchestrate, review and merge become the
first workflow to be rebuilt as a skill. **Replaces** architecture.md §5 Phase 7's "gateway-mediated
spawning" sketch.

## Context
agentplane runs sandboxed agents with no secrets, behind one gateway (ADR 0003, 0011). Above it,
`orchestration/` (ADR 0026, 0028, 0030) hard-codes one workflow: the operator runs `orchestrate`, which
takes a tracker issue through an implementer and an Opus reviewer and fast-forwards the operator's `main`.

The operator wants more shapes than that: always-on agents on Telegram, agents responsible for a domain
that start their own workers, workers with their own subagents, and pipelines nobody has planned yet. They
set the direction (2026-12-16):
- agentplane is **flexible plumbing for agents**, in the Unix tradition: small primitives that compose
  into shapes nobody designed in advance.
- **Workflows live in agent skills**, not in agentplane: orchestration, review, merging, pacing and roles
  such as a chief of staff.
- **No hierarchy in the design.** Agents form a network that can be rewired. Hierarchies happen (a worker
  and its subagents), but nothing requires one, and there is no single coordinator.
- **Merging is solved with git access, not infrastructure.** Some agents may be trusted to pull and push;
  the git host enforces branch rules.

Today only the operator can act outside a sandbox, through `sudo -u agentplane agentctl`. An agent can't
spawn, run or message another agent, can't push code, and can't be woken except by its own cron or
Telegram.

## Decision

### The principle
agentplane provides **primitives** (things an agent can do outside its sandbox) and a **capability model**
(who may do them). Anything that decides *what* to work on, *in what order* or *whether it is good enough*
is a workflow and belongs in a skill. A feature request is first sorted: primitive or workflow?

| Unix | agentplane |
|---|---|
| process | agent: a container with its own identity (gateway key) |
| executable | profile |
| syscall boundary | the gateway: every action outside a sandbox crosses it and is logged |
| fork/exec, wait, kill | spawn, run, status, destroy |
| permissions | capabilities, granted by profile |
| file owner, permissions | owner (the agent that spawned it) plus named `control` grants |
| pipes, sockets | messages |
| cron, inetd | triggers |
| shell scripts | skills |

### Primitives
1. **Lifecycle, for agents as well as the operator.** `spawn`, `run`, `status`, `destroy`, `send-in` and
   `fetch-out` (today's `bundle-in`/`bundle-out` and `push`/`pull`), offered to agents as MCP tools on the
   gateway's `:3000` route. Behind them is a small host service, the **broker**, that calls `agentctl`.
   Arguments are the same fixed, validated ones `agentctl` takes today; the agent's own prompt or input to
   `run` goes on stdin, as now.
2. **Git access, as a grant.** A gateway route to a git host, with the credential injected by the gateway
   as it does for LLM keys. Per agent key: which repos, and read or push (the gateway can tell
   `git-upload-pack` from `git-receive-pack`). Branch rules (which branches an agent may push, required
   checks, who may merge into `main`) are the **git host's** configuration, not agentplane's. The git
   host is **GitHub** (operator, 2026-12-16): a fine-grained token or GitHub App held by the gateway,
   limited to listed repos; rulesets (protected `main`, required checks, agents pushing only to their own
   branch prefix) and Actions are the merge gate, so agentplane builds no CI. Agents without the grant
   keep using bundles into quarantine refs (ADR 0020).
3. **Messages.** `send(to, body)` and `recv()`, with a durable mailbox per agent in the broker's SQLite,
   addressed by agent name; topics later. The mailbox is the primitive; agentplane doesn't depend on the
   tracker, and skills that coordinate through issues use the tracker's MCP tools as well (operator,
   2026-12-16). Bodies are size-limited text, and are always data to the recipient, never authority.
4. **Triggers.** "When X, run agent Y with input Z": X is a schedule, a message arriving, or (later) a push
   to a branch. This gives short-lived agents the behaviour of long-lived ones, and long-lived ones a way
   to be woken besides Telegram.
5. **Ownership and control.** Every agent has an **owner**: the agent that spawned it, or the operator.
   An owner may control (run, destroy, send-in, fetch-out) what it owns. Other agents may control it only
   through a `control` grant that names it (below). When an owner is destroyed, everything it owns is
   destroyed with it, depth-first (amended 2026-12-19; this first said orphans pass to the operator, as
   orphaned processes pass to init). Ownership is a record,
   not a group: there are no accounts, and no tree is enforced. Per-agent budgets (ADR 0015) stay as they
   are. **Tags** (set at spawn, inherited by what an agent spawns; called labels here until ADR 0041 built
   them) are for summed cost and stopping a group without `kill-all`. A group concept (accounts) waits until a budget has to be enforced
   across a group.

### Capabilities
A profile gains a `grants` section, for example:

```yaml
grants:
  spawn: [pi-dev, pi-web]            # profiles this agent may spawn
  control: [reviewer-*]              # agents it may also run, destroy, send-in, fetch-out (besides its own)
  git: {agentplane: push}            # repo -> read | push
  message: [owner, coordinator]      # agents it may send to (`owner`: whoever owns it)
  triggers: true
  notify: false                      # agentctl notify to the operator (ADR 0029)
```

Names in `control` and `message` are agent names or patterns (agentctl's name rule plus a trailing `*`).
These grants are how agents that aren't owner and owned get wired together: the network is reshaped by
editing grants, not by building a hierarchy in.

No grants, the default, means today's behaviour: the agent can reach only its own LLM, MCP and Telegram
routes.

**The no-escalation rule** (the one security rule that has to stay in agentplane, whatever the workflows):
**an agent may spawn only profiles that hold no more power than it does.** A profile P is dominated by
agent A's profile when, on every dimension, P's value is at most A's:

| Dimension | Order |
|---|---|
| network | `sealed` < `web` |
| Claude route (ADR 0017, 0034) | no < yes (`claude_code.enabled`) |
| git, per repo | none < read < push |
| spawn, control, message | subset |
| MCP tools | subset |
| budget, memory, pids | ≤ |
| triggers, notify | false < true |

This is checked **statically**: `render.py` refuses an install where a profile lists in `spawn` a profile
it doesn't dominate. At runtime the broker only checks that the profile is in the caller's `spawn` list.
Spawn takes no overrides (no per-call budget, network or model), so the static check can't be bypassed.

**Control follows the same rule.** Running an agent with input is driving it with all of its power, so an
agent may control another only if its own profile dominates the target's. For what it owns this holds by
the spawn rule; for a `control` grant it is checked at each call, against the target's profile. A
`message` is weaker: it is data the recipient may ignore, so it may go to a more powerful agent. But a
cooperative recipient acts on requests, so a grant to message one is a deliberate choice in the profile,
not a default.

The operator stays unrestricted: `sudo -u agentplane agentctl` keeps every subcommand.

### Where things run
- **The broker** is a host service under its own system user, allowed by sudoers to run only
  `agentctl`'s agent-facing subcommands as `agentplane`. It is not a container: it needs `agentctl`, and
  the Docker socket is never mounted into a container (CLAUDE.md invariant). It keeps run jobs, and later
  the mailboxes and triggers, in SQLite under `/var/lib/agentplane-broker/`. The ownership record is a
  file in the agent's directory, kept by `agentctl` (see "Decisions for implementation").
- **Identity:** the gateway authenticates the agent's key and passes the agent's name to the broker in a
  header it sets itself (and strips from the request). The broker accepts calls only from the gateway and
  trusts no other source of identity.
- **Policy lives in agentctl:** the broker passes the caller as `--as <agent>` (a validated name), and
  `agentctl` checks the caller's grants and ownership before acting. There is one place where policy is
  enforced, for the operator's calls and agents' calls alike.

### What stays as it is
Sandboxing (ADR 0001), per-agent identity and budgets, the gateway as the only holder of secrets, network
modes, bundles and quarantine refs, `kill-all`, `status --json` (gaining `owner`, `tags` and
`grants` fields, schema 1 additions).

### Workflows become skills
A skill is instructions plus scripts in an agent's image or workspace (reviewed ones baked into the image,
per ADR 0012's rule for pi extensions; the standard set is a skill library, in its own ADR), using the
primitives. The first ones:
- **orchestrate:** take an issue, spawn an implementer, send the repo in, run it, fetch the result.
- **review and merge:** review a pushed branch; an agent with merge rights on the git host merges it.
- **coordinator / chief of staff:** a ZeroClaw profile with Telegram, `spawn`, `message` and `control`
  grants, and a skill. Run any number of them, or none.

`orchestration/` keeps working from the operator's clone until its skill version works, then retires. The
tracker becomes an MCP backend behind the gateway (planned in the self-hosting MVP plan), used by skills
that want it; agentplane doesn't depend on it.

## Consequences
- **The broker is a new privileged component.** Whoever controls it can do what the grants allow for any
  agent, with the operator's level of access to `agentctl`'s agent-facing subcommands. Keep it small, give
  it no other privileges, and keep policy in `agentctl`, where the test suite already checks argv, flags
  and sudo calls (ADR 0022).
- **Agents now act on agents.** Prompt injection can spread along every edge: messages, bundles, pushed
  branches and run input. The rule is that **authority comes only from grants, never from text**: no
  message or file widens what an agent may do. Grants are what bound the damage.
- **Exfiltration:** a pushing agent can move data to the git host. It is the operator's own git account, so
  that's accepted. A sealed agent with a git grant gains a way out of its network: grant git to sealed
  agents only when that's intended.
- **Claude subscription limits** (ADR 0009) are shared by every Claude-enabled agent, including spawned
  ones. Grants should name Claude-enabled profiles in `spawn` sparingly.
- **Memory:** `--memory` is a ceiling, not a reservation. The operator expects real use to be far below
  the profiles' limits. Concurrency should be decided by measured use, not limits. `TODO`: measure agents
  with `agentctl ps` (the assistant idle and busy; a pi-dev agent running `tests/run.sh`).
- **ADR 0030's accepted risk moves:** an agent's verdict is no longer the only gate before `main`; the git
  host's rules (required checks run by the host's own CI, protected branches) can be, set by the operator.
  Code merged on the git host still reaches the operator's machine only when they pull it.
- The CLAUDE.md invariants hold: no secret enters an agent (git credentials stay in the gateway), the
  Docker socket stays unmounted, `agentctl` keeps fixed subcommands and validated names.

## Order of work
1. Measure real memory use (the operator; `agentctl ps`).
2. `grants` in profiles, the static no-escalation check in `render.py`, ownership and `--as` in
   `agentctl`.
3. The broker and the lifecycle MCP tools; one profile with `spawn` and `control`.
4. The git route and grant, for one repo.
5. Port orchestrate, with review and merge, to a skill using 3 and 4.
6. Messages, then triggers.

## Decisions for implementation (operator, 2026-12-19)
Settled with the operator before building, one by one. Where a line says "(mine)", it's an implementation
choice made without them, recorded so it can be overruled. These decisions win over the sections above
where they differ.

### Scope and order of this round
0. **The Claude token moves into the gateway first** (`docs/plans/claude-token-in-gateway.md`, ADR 0034).
   Once agents spawn Claude-enabled agents, each child would otherwise hold the real token. With it in the
   gateway, spawning hands out no secret, and the git route reuses the same injection pattern.
1. **Memory:** the caps below start conservative, `TODO: measure under load` (a pi-dev agent running
   `tests/run.sh`, read with `agentctl ps`), then retune.
2. **Grants, ownership, `--as`, naming and destroy cascade** in `render.py` and `agentctl`.
3. **The broker and the lifecycle MCP tools**, with the `pi-lead` profile.
4. **The git route**: the GitHub plan's stages 1 and 2 (git, and REST by level), the `merge` grant, and an
   Actions workflow.
5. **The orchestrate skill** (review and merge included) for `pi-lead`.

Messages and triggers (step 6) are a later pass, specified when a skill needs them. Until then
`render.py` refuses the `message` and `triggers` grants, as it refuses `mcp_tools` until MCP backends exist.

### The first spawner: `pi-lead`
A new profile, driven by the operator with `agentctl run pi-lead < issue.md`, as `orchestrate` is today:
```yaml
kind: pi
network: web
memory: 2g
pids: 1024
claude_code: {enabled: true, model: claude-opus-5-5}
budget: {usd_per_day: 300, tokens_per_day: 500000000}   # must dominate pi-claude's
skills: [orchestrate]
grants:
  spawn: [pi-dev, pi-claude]   # implementer, Claude reviewer (ADR 0030)
  spawn_max: 3
  git: {agentplane: merge}
  notify: true
```
Only `pi-lead` holds a git grant. Its children get the repo with `send-in` and hand work back with
`fetch-out`; `pi-lead` pushes, opens the pull request and merges. A Telegram coordinator comes later, as
grants on `assistant` plus a ZeroClaw prompt (ZeroClaw doesn't read Agent Skills, ADR 0033).

### Grants and the no-escalation rule
- Keys: `spawn`, `spawn_max`, `control`, `git`, `notify` (and later `message`, `triggers`). The profile
  schema stays closed: an unknown key is an error.
- **`spawn_max`** (required with `spawn`): the most live agents this agent may own at once.
- **Git levels:** none < read < push < **merge**. `merge` adds the merge call on that repo.
- **Dimensions** as in the table above, plus `spawn_max` (≤) and git's `merge` level. "Claude token" reads
  as "Claude access" (`claude_code.enabled`) once the token is in the gateway. **Skills are not a
  dimension** (mine): a skill is instructions, not power.
- **No cycles in the spawn graph:** `render.py` refuses a profile that can reach itself through `spawn`
  lists, a self-loop included. Workers can still have subagents (A spawns B spawns C); depth is finite and
  the total is bounded by the `spawn_max` values along each path.

### Limits
- **Per agent:** `spawn_max`. At the limit, spawn is refused with the agent's live children and their
  ages, so a skill can see what to destroy.
- **Per host:** `MAX_AGENTS` in the site config, 6 to start (`TODO: measure`). It counts every live agent,
  the operator's included, and refuses only spawns by agents.
- No cap on Claude-enabled agents of its own yet: with one spawner, `spawn_max` bounds it.
- The operator stays unrestricted.

### Ownership, lifetimes, names
- **The record** (mine): `agents/<name>/owner`, holding the owner's name or `operator`, written by spawn
  beside `profile` and `kind`. `agentctl` reads it for policy and the cascade; the broker keeps no copy.
- **Destroy cascades,** depth-first, children before their owner, for the operator too: `agentctl destroy
  pi-lead` also destroys its children, and prints what it is about to remove. Work nobody fetched is
  lost, so skills fetch before they destroy. `kill-all` is unchanged: it stops, and destroys nothing.
  Implementation notes (mine): destroy first marks the agent as being destroyed, and `--as` calls from a
  marked agent are refused, so a child can't spawn while its owner is going. Each child's `agent_lock` is
  taken in turn; if one is held, the destroy stops there and says so, and rerunning it continues.
- **No expiry.** Skills clean up after themselves. An idle timeout is a later grant, if leaks appear.
- **Names:** an agent gives a suffix and `agentctl --as` builds `<caller>-<suffix>` (`lead` spawns
  `impl`: `lead-impl`). Over 31 characters is refused. Names the operator gives are used as given. So
  `control: [lead-*]` names a whole subtree.

### What agents can see and do
- **MCP tools** on the gateway's `:3000` route, one per `agentctl` subcommand (mine): `spawn`, `run`,
  `result`, `status`, `destroy`, `send-in`, `fetch-out`, and `notify` with the grant. Not offered: `logs`
  (the next to add if debugging children is hard), `push`/`pull`, and the operator's commands (`recreate`,
  `attach`, `diag`, `ps`, `kill-all`, `resume`, `up`, `down`, `reload`).
- **`status`** shows the caller, what it owns at any depth, and what its `control` grants name. Nothing
  else. `status --json` gains `owner` and `grants` (schema 1 additions; `tags` in ADR 0041).
- **`run` returns at once** (mine): the broker starts `agentctl --as <caller> run <agent> [--in <repo>]`
  with the input on stdin, stores the output in a job, and returns its id; `result(job)` gives state and
  output, size-capped. One running job per caller and target agent; input size-limited.
- **`send-in` and `fetch-out` stay inside the broker** (mine): `bundle-out <caller> <repo> | bundle-in
  <child> <repo>`, and the reverse. The model never handles the bytes; they arrive as quarantine refs
  (ADR 0020).
- **The operator is not told about each spawn or destroy.** The broker logs every call to the journal
  (caller, tool, arguments, outcome, refusals included); `status` shows owners. Skills report outcomes
  through `notify`.

### The broker (mine, unless noted)
- A stdlib Python service (`bin/broker.py`: `http.server`, `sqlite3`), so no new pin, under the system user
  `agentplane-broker`, in neither the docker nor the agentplane group (install.sh refuses either). State in
  `/var/lib/agentplane-broker/broker.db`, the unit's StateDirectory: `/var/lib/agentplane` is agentplane's
  0750 home, which the broker can't enter.
- sudoers lets that user run only `agentctl --as <name> <agent-facing subcommand> …`, as an anchored
  regex like the existing unit rule. The operator's rule is unchanged.
- `agentctl` subcommands accept `--as <agent>` (a validated name). Without it the caller is the operator.
  With it, `agentctl` checks the caller's grants, ownership and `spawn_max`, and refuses calls from an
  agent being destroyed or after `kill-all`.
- **Transport** (prototype, 2026-12-19, pinned v1.8.1 run natively): agentgateway has no Unix-socket
  backend. Its config schema's backend `host` is "Hostname or IP address"; `unix:/path` appears only for its
  admin, stats and readiness listeners and SPIFFE. `--validate-only` rejects `host: "unix:/p"` and
  `"unix:///p"` ("invalid format") and `"/p"` ("no host"). A socket would also need gVisor's `--host-uds`,
  which Docker's runsc runtime doesn't set (inferred; untested, as rootless runsc fails on this host). So the
  broker listens on the host's address on the ap-mcp bridge (the first address of `NET_MCP_SUBNET`, which
  Docker gives the bridge), port 3100. The firewall accepts that port from `br-ap-mcp` alone and drops it from
  everywhere else, the host's own processes included.
- **Identity** (measured, same prototype): the MCP target sets `x-agentplane-agent` from `apiKey.user`
  (`transformations.request.set`). The backend saw exactly the key's user on `initialize`,
  `notifications/initialized`, `tools/list` and `tools/call`, also when the client sent that header itself,
  in either case. The apiKey policy removes the agent's token, and no key or a wrong one is a 401 at the
  gateway. The broker refuses a call without exactly one valid header, or naming `operator` (403).
  `tests/test_gateway_validate.py` (BrokerRoute) runs the rendered listener in front of the broker.
- **So nothing but the gateway may be on ap-mcp.** Anything attached there could reach the broker and name
  any agent. The fetch/search backends once planned for ap-mcp need a network of their own, or the broker a
  backend key (a new secret), first. The template says so beside the target.
- **Visibility:** every agent key may list and call the broker's tools (`mcp.tool.target == "broker"`,
  after the deny-all rule); agentctl refuses what the caller's grants don't allow. `TODO`: hide them from
  agents with no grants (a rule per key, rendered from its profile).
- **Timeout:** the gateway's default for an MCP backend is 10 s (measured: "upstream call timeout"). The
  target sets `requestTimeout: 900s`, since an `--as` spawn may wait 5 minutes for the spawn lock, then build.
- **Jobs:** one running job per caller and target agent (a partial unique index on both); a job is its
  caller's own; input at most 64k characters; `result` keeps the last 64 KiB of output. A refused or failed
  run is a failed job, and its `result` a tool error. Jobs running when the broker stops are marked `lost` at
  its next start (the run itself may finish; its output is lost). Finished jobs are kept 1 day. No long
  poll: callers poll `result`.
  - Keyed by target alone, the slot was taken before agentctl's policy check, so any agent could hold
    any other's by naming it. Now a refused caller holds only its own key. The cost: two agents that may
    both run one target (its owner and a `control` grant) can run it at once; agentctl's `run` takes no
    lock, so their pi runs share the container and its `/workspace`.
  - Results outlive the agent: jobs are keyed by the caller's name, and a re-spawned agent of the same
    name can read its predecessor's results for that day. It needs the job id (48 random bits; no tool
    lists jobs), which the old agent's owner may still hold and pass on. Deleting a caller's jobs at its
    destroy would close this, but the operator's destroys don't pass through the broker.
- **Limits** (review, 2026-12-19): at most 8 agentctl calls in flight (`run`'s and `result` aside), 2 per
  caller; at most 8 running jobs, 4 per caller. Over a cap the call is a tool error at once
  (`broker: busy:`; outcome `busy` in the log), never a wait. Two pools, so long runs can't starve
  `destroy`. Child output reaches the broker only through pipes, of which it keeps the tail (stdout 64 KiB,
  stderr 8 KiB), so nothing is spooled to disk; the unit adds `PrivateTmp=yes` and `LimitFSIZE=1G`
  (reasons in the unit), the latter capping the database, the one file the broker writes.
- **Review fixes** (2026-12-19): text with a lone surrogate (valid JSON, no UTF-8) is refused as invalid
  before any job exists; a job whose thread can't start is deleted, not left running; `send-in` and
  `fetch-out` report bundle-in's refusal rather than the broken pipe it leaves bundle-out.
- **Logs:** one JSON line per tool call in the journal: caller, tool, arguments (`run`'s input and
  `notify`'s message by size only), outcome (`ok`, `invalid`, `refused`, `error`) and the first 500
  characters of an error. The gateway's access log has the full arguments too (`tool_args`; measured on a
  real `tools/call`), so it holds `run` inputs and `notify` messages.
- **pi's MCP client** (step 5): every pi agent mounts a rendered `mcp.json` read-only, naming the gateway's
  `:3000/mcp` with the agent's token for an agent whose profile has a broker grant, and nothing for the rest
  ("Built: step 5" below). Checked natively end to end; `TODO` on the host: `pi mcp list` in pi-lead.
- `TODO` on the host (not yet checked): the gateway reaching the host's ap-mcp address from the
  `--internal` network under runsc; the firewall chain live; sudo from the nologin broker user with no
  terminal; a `send-in` through sudo.

### Git and GitHub
- **The boundary** (operator): agentplane enforces which repos an agent reaches and at what level (read,
  push, merge). Everything finer (branches, approvals, required checks, races between agents) is GitHub's.
  A gap below that line is fixed with a GitHub setting or a separate repo, not with a parser in the
  gateway. So the GitHub plan's ref-name body inspection is dropped, and its REST allowlist becomes a
  coarse mapping: read is GET on the repo (plus `user`, `rate_limit`, `meta`); push adds creating and
  updating pull requests and comments; merge adds `PUT /repos/<owner>/<repo>/pulls/<n>/merge`. GraphQL
  stays refused until the plan's stage 3, so skills use `gh api` REST calls.
- **Credential: a GitHub App** (operator), with 1-hour installation tokens minted by `agentctl
  github-token` on a timer, as in the plan. Permissions: contents and pull requests read-write, metadata
  read, **no `workflows`**.
- **Merge policy: checks only, no required approvals** (operator). `pi-lead`'s skill has a Claude reviewer
  check the branch (ADR 0030), then merges through the `merge` grant, passing the reviewed commit as
  `sha`, so GitHub refuses the merge if the branch moved after review.
- **What the merge grant can merge** (recorded 2026-12-19): any pull request in the repo whose required check
  passes, with 0 approvals, not only those from `agents/**` branches. The gateway allows the merge call for
  every pull request number, and the rulesets don't restrict heads. The required check runs `tests/run.sh`
  from the pull request itself, so a pull request can weaken it. Only `.github/workflows/` is protected, by
  the App's lacking `workflows`. The skill's `land` merges only its own branch's pull request, which is a
  skill's rule, not a control. SECURITY.md lists this as an accepted risk.
- **Rulesets on `main`:** require a pull request and the required check, block force pushes and deletion,
  0 approvals, no bypass for the App. Branches outside `agents/**` may be created or updated only by the
  operator. The App may not create or delete tags.
- **Per-agent branch prefixes are not enforced** (operator): any agent with push on a repo can overwrite
  another's `agents/**` branch there. Merging only the reviewed `sha` keeps that from reaching `main`. In
  this round only `pi-lead`'s tree pushes.
- **The required check:** an Actions workflow running `tests/run.sh`, installing shellcheck, python3-yaml
  and the agentgateway binary pinned in `versions.env`.
  Built: `.github/workflows/checks.yml`, the job (status check) named `tests`, which the ruleset requires.
  It runs `tests/run.sh --strict` (ADR 0022, 0037) on every pull request and push to `main`.
- **Site config:** `GITHUB_REPOS="agentplane=RohanM/agentplane"` (short name used in grants = owner/repo),
  `GITHUB_APP_ID`, `GITHUB_INSTALLATION_ID`. Only `agentplane` to start.
- **ADR 0030's accepted risk moves further:** an agent-reviewed, CI-checked commit reaches `main` on GitHub
  with no human in the loop. It reaches the operator's machine only when they pull and run `install.sh`.

### The operator's part
- Create the GitHub App (permissions above), install it on `RohanM/agentplane` only, put its private key at
  `/etc/agentplane/secrets/github/app.pem` (root:agentplane 0640) and its ids in `site/site.env`.
- Set the rulesets above on the repo.
- Optionally, measure memory under load (step 1) so the caps can be retuned.

## Built (2026-12-19): step 2
- **`render.py`:** `grants` in the profile schema (`spawn`, `spawn_max`, `control`, `git`, `notify`;
  `message` and `triggers` refused). `load_profile` applies the no-escalation rule statically: each profile
  in `grants.spawn` exists, holds no more power than this one (`POWER`, `escalations()`), and no spawn list
  leads back to the profile itself. `render.py dominates A B` answers agentctl's control check.
  `status-json` gains `owner` and `grants`.
- **`agentctl`:** `lib/agentctl/policy.sh` (`--as`, owners, the control check, `spawn_max`, `MAX_AGENTS`).
  spawn writes `owner`; destroy cascades (`doom` and `destroy_one` in `lifecycle.sh`).
- **`pi-lead`**, with `skills: []` until step 5. Its git grant is checked for form and counts for
  dominance, but does nothing until the git route (step 4).
- **Site config:** `MAX_AGENTS=6`; `GITHUB_REPOS`, which nothing reads until step 4.
- **Implementation choices (mine):**
  - The Telegram `channel` is a dimension too: like `notify`, it reaches the operator. So a pi profile
    can't spawn a ZeroClaw one.
  - `operator` is a reserved name. An agent with that name would own every agent the operator spawned.
  - `--as A notify` puts `A: ` before the text, so a message from an agent can't pass for one from the
    operator's own tools.
  - Control patterns compare by what they name: `lead-*` dominates `lead-impl-*` and `lead-x`.
  - A live agent is a directory holding `profile`. A spawn that failed part-way counts towards
    `spawn_max` and `MAX_AGENTS` until it is destroyed; the refusal lists it.
  - `--as` spawns run one at a time (`$AP_HOME/spawn.lock`, waited for up to 5 minutes), so two can't both
    pass a limit. Each also holds the caller's agent lock, so it and a destroy of the caller exclude each
    other.
  - destroy takes the lock of, and marks, every agent in the tree, top-down, before it removes any. If a
    lock is held it stops with nothing removed; the marks stay, so the tree can't act until a rerun.
  - With `--as`, `status --json` lists what the control grants name whether or not the caller dominates
    it; `run` and `destroy` check dominance. `--as` takes only `status --json`.
  - Refusals by policy exit 3, with `agentctl: refused:`. Usage and name errors keep exit 1 or 2; a
    name over 31 characters is a name error.
  - `--keep-workspace` keeps only the named agent's workspace; what it owns is removed in full.
  - An `--as` spawn is refused onto any agent directory that exists (a kept workspace, or what a failed spawn
    left): it would read or wipe files its caller never owned, and record the caller as their owner. Only the
    operator's spawn reuses one (fixed 2026-12-19).

## Built (2026-12-19): step 4, GitHub through the gateway
The GitHub plan's stages 1 and 2 (`docs/plans/github-stand-in-tokens.md`), with "Git and GitHub" above
winning where they differ.
- **Gateway:** a listener `github` on `:4200`, TLS, and two routes: git smart HTTP
  (`/<owner>/<repo>[.git]/(info/refs|git-upload-pack|git-receive-pack)`) on to `github.com`, and `/api/v3/`
  on to `api.github.com` with `/api/v3` removed. Each route's `backendAuth` reads the App's token from a file
  (Basic `x-access-token:<token>` for git, Bearer for REST), so the agent's credential never goes upstream.
- **`render.py`:** the `gateway` command takes the site's `GITHUB_REPOS` (an eighth argument) and renders
  the listener's keys and rules from each profile's `grants.git`. `render.py github-grants` refuses a
  profile whose grant names a repo the map doesn't, which stops spawn and recreate, and `install.sh` refuses
  one a live agent uses. The gateway render only leaves such a grant out, with a warning, so that it can't
  block another agent's revocation (destroy) or `resume` (fixed 2026-12-19: it used to fail every render).
  `GITHUB_ACCESS` holds the levels as data. `profile` prints `P_GIT`, and
  `github-request` and `github-creds` build and check the token request.
- **`agentctl`** (`lib/agentctl/github.sh`): the certificate at the first config apply; the agent flags;
  `github-token`; `agentplane-github-token.timer` every 30 minutes, enabled by `install.sh` when `site.env`
  sets `GITHUB_APP_ID`. `up gateway` mints a token for the new container.
- **Images:** the gateway's entrypoint is `gateway-start`, which makes the empty token files before
  agentgateway starts. The pi image gains `gh`, GitHub's release binary pinned with its checksum in
  `versions.env` (`GH_*`; `tests/run.sh` fetches the same one), with telemetry and update checks off, and
  gains the CA mount point.
- **Firewall:** 4200 joins the gateway ports open to `ap-web` and `ap-sealed`.
- **Implementation choices (mine):**
  - **git sends the stand-in up front**, as `http.https://gateway:4200/.extraHeader`, not through the plan's
    credential helper. agentgateway's 401 carries no `WWW-Authenticate`, so git 2.43 runs the helper but
    then fails without sending its answer. Setting the header from a response transformation doesn't
    reach the apiKey's 401 (both checked natively). git's settings come as environment config
    (`GIT_CONFIG_COUNT`, git 2.31 or later), so there's no file to mount: the `insteadOf`, the CA and the
    header. The header's value (Basic `x-access-token:<agent token>`) passes to docker by name, as
    `GH_ENTERPRISE_TOKEN` does. The listener takes the agent token as `token`, `Bearer` or Basic, and each
    agent's key list holds both forms.
  - **The CA reaches tools without a rendered bundle:** one read-only directory (`$GW_DIR/tls/ca`: the CA
    and its OpenSSL hash link) at `/etc/agentplane/gateway-ca`. `SSL_CERT_DIR` lists it before
    `/etc/ssl/certs`, which covers gh (Go), curl and Python. `NODE_EXTRA_CA_CERTS` covers Node, and git's
    `sslCAInfo` is set for the gateway's URL only. Public hosts still verify, each checked natively.
  - **The CA's key is never written down:** it is made in memory, given to openssl through pipes, and
    dropped once the leaf is signed. It is name-constrained to `DNS:gateway` (critical), with a path length
    of 0, and lasts 10 years. The leaf and CA are kept while the leaf verifies. Replacing them takes `up
    gateway`, then a recreate of each agent with a git grant (its mount still holds the old directory).
  - **The token lives in the gateway's tmpfs** (`/tmp/github`), written by a fixed script on `docker exec
    -i`'s stdin, so it never reaches the host's disk or a command line. agentgateway reloads the files
    within about a second, whether written in place or renamed in (checked natively). A deleted file keeps
    the last value. A missing file fails validation and start, so the entrypoint creates empty ones, and
    an empty file sends GitHub an empty credential (401).
  - **One installation token,** narrowed in the request to the mapped repos and the App's three
    permissions. So all of `GITHUB_REPOS` must belong to the installation's one account (`install.sh` and
    `github-token` check this).
  - **Rules:** owner and repo match case-insensitively (as GitHub does), with `.git` optional, and the
    whole query checked where git names its service. No path may hold a `.` or `..` segment. The read API's
    tail may contain only characters that need no escaping, so no `%`. Without these, `%2e%2e` and `\`
    passed through unchanged to the upstream (checked natively before the fix). GraphQL is refused. The
    `push` level is: create and update (`PATCH`) pull requests, and create and edit issue and PR comments.
    Review requests are left out.
  - **`grants.git` needs `kind: pi`:** gh and the CA mount point are in the pi image only.
  - **Failures:** `github-token` notifies the operator through `agentctl notify` and exits 1. Under the
    kill switch it does nothing and exits 0, since there's no gateway to write to and `resume` mints a token
    through `up gateway`. A config apply to a gateway that predates `:4200` is refused, with the remedy.
- **Checked natively** (pinned v1.8.1 and local mocks; `tests/test_gateway_validate.py` GitHubRoute):
  - the read/push/merge/other-repo/prefix matrix and the path guard;
  - exactly one `Authorization` upstream, the gateway's, with the real host;
  - token file rotation without a restart, and no token of either kind in the access log;
  - real git clone and push with agentctl's exact environment;
  - step 5's `land merge` (push, find or open the pull request, wait, merge the reviewed `sha`), run with real
    git and the pinned gh in that environment, through the gateway (GitHub's REST side is the skill tests'
    stand-in). Every request carried the gateway's credential, and gh and git tried no other host;
  - the certificate as agentctl makes it (name constraint, no CA key on disk).

  Checked by hand:
  - gh 2.23 and 2.45 (2.108, the pinned one, is in the suite): `gh api` reads, `POST .../pulls`,
    `PUT .../merge` with `-f sha=`, another repo 403, and `gh pr list` refused (GraphQL 403);
  - the real `github.com` and `api.github.com` with a fake token both answered 401 for it, which shows TLS
    re-origination, the rewrites and the credential reaching GitHub;
  - Node, curl and Python trusting the CA and still trusting public hosts.
- `TODO` on the host (not yet checked):
  - the operator's App and rulesets;
  - `github-token` against GitHub;
  - the token file reloading in the runsc gateway (`smoke.sh github` checks the reload log line);
  - the CA mount and environment under runsc;
  - a push and a merge with the real token;
  - `tests/smoke.sh gateway-auth github`.
- **Consequence:** a gateway restarted by its unit (a crash, not `up gateway`) starts with empty token files
  and gets a token at the timer's next run, up to 30 minutes later. `TODO`: mint from the unit once the
  container is up, if that gap matters.

## Built (2026-12-19): step 5
- **pi's MCP client:** `render.py pi-mcp` writes pi's `<agentDir>/mcp.json` (pi 1.10.0's format, read from
  the package: `docs/mcp.md` and `dist/extensions/mcp/config.js`). An agent whose profile has `spawn`,
  `control` or `notify` gets one server, `agentplane`: `http://gateway:3000/mcp`, its gateway token as a
  literal `Authorization: Bearer` header (as in `models.json`; render refuses a token that isn't 64 hex, so
  pi's `${VAR}` and `!command` expansion can't apply), `exposure: direct` (eight small tools, named
  `mcp__agentplane__<tool>`, which pi-claude-bridge forwards to Claude Code as it does pi's other tools), and
  `timeout: 900` (seconds, as the gateway's `requestTimeout`; pi's default is 60, and an `--as` spawn may
  wait 5 minutes for the lock). Every other pi agent gets `{"mcpServers": {}}`. agentctl renders it at
  spawn and recreate beside `models.json`, and mounts it read-only.
  - Checked natively (2026-12-19): pi 1.10.0 from the image's lockfile, the rendered MCP listener in the
    pinned agentgateway v1.8.1, and the broker with a stub agentctl. `pi mcp list` with pi-lead's file:
    "agentplane: connected, 8 tools". With pi-web's: "No MCP servers configured". `pi --print`, with a fake
    model calling `mcp__agentplane__status`, got `{"agents": []}` back, and the stub saw `--as lead status
    --json`. Not in the suite: it needs node and npm, and `--strict` fails on a skipped test.
    `tests/test_gateway_validate.py` runs the skill's `wait-job`, with the `mcp.json` render writes, through
    the same gateway to the broker.
- **The orchestrate skill** (`images/pi/skills/orchestrate`), in `pi-lead`'s `skills`. The operator spawns
  `pi-lead` (`agentctl spawn pi-lead lead`) and runs it on a file whose first line is
  `/skill:orchestrate <owner>/<repo>`, the issue below it (`agentctl run lead < issue.md`). The skill
  clones the repo through the git route, then:
  - spawns `<lead>-impl` (`pi-dev`), sends the repo in, runs it with the issue (ADR 0026's prompt), waits,
    fetches its `task/<slug>` branch out and destroys it;
  - spawns `<lead>-review` (`pi-claude`) and does the same with ADR 0030's review prompt and nonce verdict;
  - on `approve` with checks `pass`, pushes the reviewed commit to `agents/<lead>/<slug>`, opens a pull
    request (`gh api` REST), waits for GitHub to report it mergeable, and merges it with `sha` = the
    reviewed commit;
  - otherwise gives the implementer one fix round with the reviewer's note, and reviews again. A second
    failure pushes the branch without a pull request, so the work is on GitHub, and stops;
  - destroys what it spawned, and notifies the operator: outcome, pull request URL, branch and commits, in
    fixed words. Nothing a child wrote or the issue said goes into the notification.
- **Scripts, where a model shouldn't improvise** (each prints one JSON line; exit 3 means "run it again",
  so no call outlasts a tool call's limits): `wait-job` polls the broker's `result` through the gateway
  and saves the output; `verdict` is `parse_review`'s strict parse (ADR 0030), ported;
  `land` pushes without force or hooks, opens or reuses the pull request, and merges only the reviewed
  `sha`, and only a pull request whose head is its own branch. `tests/test_orchestrate_skill.py` drives them against the broker (stub agentctl), a bare repo
  standing in for GitHub, and a fake `gh`.
- **Implementation choices (mine):**
  - `mcp.json` is mounted for every pi agent, empty without a broker grant, rather than mounted only for
    some: one code path, and the agent can't write its own. A `git`-only grant gets no server: the broker
    has nothing for it.
  - **`disable-model-invocation: true`** (ADR 0033's `TODO`, for this skill): pi expands it only when the
    input starts with `/skill:orchestrate`, so the skill's rules come before the untrusted issue in the
    same message, and a model never starts spending agents and merging because an issue resembled the
    description. The cost: input without the line is a plain prompt to pi-lead, which then works on the
    issue itself, with its grants. The README's usage puts the line first.
  - **Merge when GitHub reports the pull request mergeable** (`mergeable_state` `clean`, `unstable` or
    `has_hooks`), not by reading check runs: the App has no `checks` permission, and the ruleset decides
    which checks are required. `blocked` and `unknown` wait; `dirty`, `behind` and `draft` stop. A refused
    merge is tried again at the next poll, where a branch that moved stops as `moved`. The cost: a failed
    required check also reads `blocked`, so it ends as `checks-pending` after 30 minutes, the pull request
    left open, rather than at once.
  - **One child at a time**, destroyed before the next is spawned, so `spawn_max: 3` is never reached.
    The fix round spawns a fresh `impl` on the reviewed branch.
  - **The reviewer's commits count**: what it fetched out must contain what it was sent (else `rewritten`,
    and only the implementer's head is used). The reviewed commit is the reviewer's head.
  - **The pull request body** holds the issue indented as a code block, so its `@` mentions and closing
    keywords do nothing on GitHub, plus fixed facts and the reviewer's note.
  - **Time:** the implementer gets 2 hours, the reviewer 1, the merge 30 minutes of checks. Past that, the
    child is destroyed or the pull request left open.
- **`orchestration/`** stayed, as ADR 0028's operator-run version, until the skill had run on the host.
  ADR 0037 removed it, and the `bd` tracker, after the skill merged PRs #1 and #3.
- **Not yet run on the host** (`TODO`): everything above in a container: `pi mcp list` in pi-lead under
  runsc; Claude Code's tool-call limit through the bridge for `wait-job` (10 minutes a call); `gh` and
  the gateway's git config in a container (step 4 built them; `land` is checked through the gateway
  natively); whether the ruleset's "restrict updates" lets the App
  merge into `main`; a first issue end to end.

## Open questions
- ~~**Broker transport**~~: a listener on the host's ap-mcp address, firewalled to that bridge; agentgateway
  v1.8.1 has no Unix-socket backend (step 3, 2026-12-19; "The broker" above).
- **Group budgets (tags, ADR 0041):** agentgateway budgets are per key. Can a budget be keyed on tag
  metadata, so the gateway enforces a summed cap? `TODO`: check with the pinned binary. Otherwise the
  broker sums from the access log and refuses new spawns past the cap (soft). If neither works well, that
  is the signal to revisit accounts.
- **Handing over ownership:** may an owner give an agent to another agent (a coordinator passing a worker
  on), or only the operator? With destroy cascading, it would also be how a child outlives its owner. Not
  needed for the first skills.
- **Git over the gateway:** built (step 4 above). Checked natively, and against github.com itself with a
  fake token. `TODO`: the same under `runsc`, and with the App's real token (host checks).
- ~~**GitHub credential**~~: a GitHub App (operator, 2026-12-19; above).
- **Messages and triggers (step 6): waiting.** Tendril (ADR 0039) covers them with comments on goals and tasks
  and with its own wakes. The operator agreed (2026-12-20) that trellis builds the mailbox and triggers only
  when something other than Tendril needs them; `render.py` keeps refusing `grants.message` and
  `grants.triggers` until then.
