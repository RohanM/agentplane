# 0032: agentplane as plumbing: primitives and capabilities, with workflows in skills

Date: 2026-12-16 · Status: proposed (direction set by the operator; nothing built). **Amends 0028** (the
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
   through a `control` grant that names it (below). When an owner is destroyed, what it owned passes to
   the operator, as orphaned processes pass to init; nothing is destroyed with it. Ownership is a record,
   not a group: there are no accounts, and no tree is enforced. Per-agent budgets (ADR 0015) stay as they
   are. **Labels** (tags set at spawn, inherited by what an agent spawns) are for later: summed cost and
   stopping a group without `kill-all`. A group concept (accounts) waits until a budget has to be enforced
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
| Claude token (ADR 0009, 0017) | none < holds the token |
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
  the Docker socket is never mounted into a container (CLAUDE.md invariant). It keeps the mailboxes,
  triggers and the ownership record in SQLite under `/var/lib/agentplane/broker/`.
- **Identity:** the gateway authenticates the agent's key and passes the agent's name to the broker in a
  header it sets itself (and strips from the request). The broker accepts calls only from the gateway and
  trusts no other source of identity.
- **Policy lives in agentctl:** the broker passes the caller as `--as <agent>` (a validated name), and
  `agentctl` checks the caller's grants and ownership before acting. There is one place where policy is
  enforced, for the operator's calls and agents' calls alike.

### What stays as it is
Sandboxing (ADR 0001), per-agent identity and budgets, the gateway as the only holder of secrets, network
modes, bundles and quarantine refs, `kill-all`, `status --json` (gaining `owner`, `labels` and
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

## Open questions
- **Broker transport:** how the gateway reaches a host service (a listener on a bridge address, firewalled
  to the gateway only, or a Unix socket mounted into the gateway). `TODO`: check agentgateway's support for
  Unix-socket backends.
- **Group budgets (when labels land):** agentgateway budgets are per key. Can a budget be keyed on label
  metadata, so the gateway enforces a summed cap? `TODO`: check with the pinned binary. Otherwise the
  broker sums from the access log and refuses new spawns past the cap (soft). If neither works well, that
  is the signal to revisit accounts.
- **Handing over ownership:** may an owner give an agent to another agent (a coordinator passing a worker
  on), or only the operator? Not needed for the first skills.
- **Git over the gateway:** `TODO`: check agentgateway proxies git's smart HTTP (streamed, large bodies,
  long pushes) and that a CEL rule can tell upload-pack from receive-pack.
- **GitHub credential:** a fine-grained personal token or a GitHub App (short-lived installation tokens,
  per-repo, its own identity on commits). Decide when the git route is built.
