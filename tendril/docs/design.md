# Tendril design

Status: 2026-12-21. Phases 1 to 6 of the build order are built, except 3b, which is a host check. Phases 4 and 5 are tested against a fake Trellis host, and the UI runs on the host behind Tailscale. All five Trellis changes are merged in Trellis (ADRs 0039 to 0043). "Build order" has progress and next steps.

Tendril runs agents toward goals. You give it a goal. An agent holds that goal over days or weeks, splits it into tasks, and starts agents to do the tasks. You watch and steer all of it from a web UI.

Trellis runs the agents. It sandboxes them, holds every secret in its gateway, and enforces who may spawn or control whom. Tendril decides what the agents work on. This split is the line ADR 0028 and ADR 0032 drew in Trellis: Trellis has primitives and grants, and workflows live above it.

## One kind of agent, two kinds of work

The braindump has bots, which hold a mid to long range goal, and workers, which do one task. Under the hood they are the same thing. Both are Trellis agents. Each is a container with a profile, a gateway key, and an owner. What differs is the work item each one is bound to.

| | Bound to a goal | Bound to a task |
|---|---|---|
| Ends when | the goal is achieved or abandoned, which may be never | the task has a result |
| Runs | many short runs, each started by an event | one run, sometimes a retry |
| Keeps state in | the goal's journal in Tendril | nothing; the result is a branch and a report |
| Spawns | task agents, within its `spawn` grant | nothing, by default |

So Tendril has one `Agent` record and two work item kinds, `Goal` and `Task`. The role follows from the item. A goal agent is not a long-lived process. Tendril runs it on an event and it exits. Its memory is the goal's journal, so Tendril can destroy and recreate its container and lose nothing.

### Names

The work items are `Goal` and `Task`. A **gardener** is the agent that holds a goal. A **sprout** is the agent that does one task. The operator chose these names on 2026-12-20, over steward and hand, and over lead and worker. They match Trellis and Tendril.

## Data shape

These types come first because everything else reads or writes them. They are written in Rust.

```rust
// Ids are sequential integers shown as G-12 and T-345.
// One server owns the database, so beads' hash ids solve a problem Tendril does not have.
struct GoalId(i64);
struct TaskId(i64);
struct AgentName(String);    // parsed against `trellis status --json`'s name_pattern
struct ProfileName(String);  // parsed against the installed profiles
struct RepoName(String);

struct Goal {
	id: GoalId,
	title: String,
	charter: String,          // what "achieved" means. Written by the operator.
	journal: String,          // the gardener's working notes. In every gardener prompt.
	gardener_profile: ProfileName,
	gardener: Option<AgentName>,
	schedule: Option<Cron>,   // an extra wake, such as "every weekday at 9"
	state: GoalState,
}

enum GoalState { Active, Paused, Closed(GoalOutcome) }
enum GoalOutcome { Achieved, Abandoned }

struct Task {
	id: TaskId,
	goal: GoalId,             // every task has one. One-off work goes under a goal such as "Inbox".
	title: String,
	brief: String,            // the sprout's prompt. Written by the gardener or the operator.
	profile: ProfileName,     // which kind of sprout
	repo: Option<RepoName>,
	blocked_by: Vec<TaskId>,
	discovered_from: Option<TaskId>,
	state: TaskState,
}

enum TaskState {
	Proposed,                                  // filed by a sprout. Never dispatched until accepted.
	Open,                                      // ready when every blocker is Done. Ready is a query, never stored.
	Running { agent: AgentName, run: RunId },
	Waiting { on: Party, question: String },
	Review { branch: String, pr: Option<Url> },
	Done { outcome: String },
	Failed { reason: String },
	Cancelled,
}

enum Party { Operator, Gardener }

// Every change appends one Event. The UI live feed and the gardener's wake digest both read this table.
struct Event { seq: i64, at: Timestamp, actor: Actor, item: ItemRef, kind: EventKind }
enum Actor { Operator, Agent(AgentName), Tendril }
```

The `TaskState` enum puts each fact in one place. A running task always has an agent. A task in review always has a branch. No second boolean has to agree with a status string.

Every task belongs to a goal (operator, 2026-12-20). A gardener is the only owner Tendril starts sprouts for, so Tendril never needs to act as the operator in Trellis. Closing a goal leaves its unfinished tasks as they are. They stop being ready, and the gardener or the operator cancels them. A closed goal accepts no new tasks.

Two kinds of text are kept apart, as ADR 0025 in Trellis did with notes and comments. `charter`, `journal`, and `brief` go into prompts, and only the operator or the owning gardener may write them. Comments, reports, and questions are data. An agent reads them, but Tendril never splices them into another agent's prompt as instructions.

## What Tendril takes from beads

You found `bd` slow. Trellis measured part of it. Its tracker tests took about 55 s of a 75 s suite (ADR 0037). The likely cause is a new process and an embedded Dolt database opened on every command, with a file lock for writes (inferred from ADR 0025, not profiled). Tendril keeps one long-running server with SQLite in WAL mode, and agents call it over MCP. No call pays for process start or opening the database.

Taken from beads:

- Tasks block other tasks, and "ready" means open with no open blocker. This is the dispatcher's main query.
- An atomic claim. The dispatcher moves a task from `Open` to `Running` in one transaction.
- `discovered_from`. A sprout that finds more work files it as a new task. Here the new task starts as `Proposed` and waits for the gardener to accept it.
- Prompt text kept apart from untrusted results, described above.
- Later, compaction. The gardener rewrites old journal entries into a summary when the journal grows long.

Left out:

- Dolt, git sync, and JSONL export as storage. Backups are SQLite's `.backup` command.
- Hash ids, explained in the data shape.
- Epics, many issue types, and labels. A goal groups tasks. Add a priority field when a queue first needs one.
- A CLI as the main interface, and files written into repos (`AGENTS.md`, hooks).

## Persistence

Tendril keeps every goal, task, comment, event, and run in one SQLite file, `/var/lib/tendril/tendril.db`, opened in WAL mode. The `tendril` process is the only one that opens it. Agents and the UI go through Tendril's API, so nothing else needs a database client.

SQLite is enough because one host and one process write to it. Postgres would add a server to run, back up, and upgrade, and it would buy concurrent writers that Tendril does not have. Move to Postgres only if Tendril has to run on more than one host.

- **Schema changes.** `sqlx` migrations in `migrations/`. `tendril serve` applies them at start, before it serves a request.
- **Source of truth.** The tables hold current state. The `events` table is an append-only log next to them, and Tendril writes both in the same transaction. Rebuilding state from events is not a goal.
- **Agent state stays in Trellis.** Tendril stores agent names and run ids, and asks `trellis status --json` for whether a container exists. It never keeps its own copy of what Trellis knows.
- **Backups.** A systemd timer runs `sqlite3 tendril.db ".backup ..."` nightly. Copying the backup off the host is the operator's choice, as with Trellis state.

## How it runs

```
operator ── browser ──► tendril (host service, Rust)
                          │  SQLite: goals, tasks, events, runs
                          │  dispatcher, wake scheduler, MCP server, web UI
                          │
                          ├── sudo ──► trellis --as <gardener> spawn | run | destroy | status --json
                          │
agents ── gateway :3000 ──┘  MCP tools: tasks, comments, journal (caller's name set by the gateway)
```

Tendril is a host service under its own system user, like the Trellis broker. It reaches Trellis in two ways.

1. **Tendril drives agents through the `trellis` command**, always with `--as`. Tendril has its own **principal** in Trellis (ADR 0040), `td`: an identity with a profile's grants and no container. Tendril spawns and runs gardeners as it, so `trellis --as td spawn <gardener-profile> g12` makes `td-g12`. When a gardener's task goes to a sprout, Tendril runs `trellis --as td-g12 spawn <profile> t345`, which makes `td-g12-t345`. Trellis then checks the gardener's `spawn` grant and the no-escalation rule, and records the gardener as owner. Trellis stays the one place where policy is enforced. Tendril never copies a grant check. Every task belongs to a goal, so every sprout has a gardener to act as. Tendril's sudoers rule allows `--as td` and `--as td-*` alone, so it is confined to its own tree. Tendril never gets the operator's full `trellis` access, which would make it root-equivalent through the `docker` group.
2. **Agents reach Tendril through the gateway**, as a second MCP target next to the broker. The gateway sets the caller's name in a header, as it already does for the broker. Tendril trusts no other identity. A gardener may edit only its own goal's tasks. A sprout may comment on its task, ask a question, or propose a task. Only agents whose profile has `grants.tendril` see Tendril's tools (ADR 0039). They see them prefixed, as `tendril_read_task` and so on. Each call must answer within the gateway's 10 s timeout for Tendril.

### The two loops

**The dispatcher** runs ready tasks. For each one it spawns a sprout with the task's profile, runs it with the brief on stdin, and records the result. The sprout clones the task's repo through the gateway and pushes the branch Tendril named, so the task moves to `Review`. A sprout without one finishes with `Done` or `Failed` and its report as a comment. Then the dispatcher destroys the sprout. Each step is keyed by task and run, so a restart in the middle resumes or cleans up and does not start a second sprout.

A sprout that needs input asks a question, which moves its task to `Waiting`, and then exits. The operator or the gardener answers. Tendril saves the answer as a comment and moves the task back to `Open`, and a new sprout picks it up. That sprout's prompt is the brief, then the question and the answer. The answer goes in as instructions, because only the operator or the gardener can write one. The question goes in quoted and labelled as text from the previous sprout, because a sprout wrote it.

**The wake scheduler** runs gardeners. These events wake a goal's gardener:

- a task under the goal changes state
- a question for the gardener
- an operator comment on the goal
- the goal's `schedule`

A goal has at most one gardener run at a time. Events that arrive during a run go into the next run's digest. Each wake is keyed by goal and the last event seq it covers, so a crash or a retry never runs the same digest twice. The gardener's input is its charter, its journal, the goal's task list, and the digest. It acts through the MCP tools and exits.

Chat with a gardener is comments on its goal. You write a comment, the gardener wakes, and its reply is a comment. The "chief of staff" in Trellis's `DREAM.md` is a gardener whose goal is "keep the other goals moving."

## What Trellis gains

You said Trellis can change in whatever way helps. These are the changes Tendril needs, smallest first. All five are merged in Trellis (2026-12-20, ADRs 0039 to 0043). Where Trellis built something different from the list below, the ADR wins:

- Change 1 (ADR 0039): tools are named `<target>_<tool>` on every site, and a per-agent grant, `grants.tendril`, decides who sees Tendril's tools, in place of one rule for every agent. A Tendril that is down drops out of `tools/list` and does not break the broker.
- Change 2 (ADR 0040): Tendril acts as a principal, `td`, and as agents named `td-*`, for `spawn`, `run`, `status --json`, `destroy`, `bundle-in` and `bundle-out`.
- Change 3 (ADR 0041): tags are two arguments, `--tag goal G-12`, at most 8 per agent.
- Change 4 (ADR 0042): `run --json --id <run> [--from <line>]` exits 0 when pi exited 0, 5 when the run ended otherwise, and 4 when it is lost. `run --id <run> --cancel` cancels a run.
- Change 5 (ADR 0043): no Trellis change. An idle pi container used about 140 MiB.

1. **Tendril as a second MCP target on the gateway.** The gateway's MCP listener on `:3000` already combines targets into one MCP server for agents, and the broker is its only target today. Tendril becomes a second target next to it, with the same `x-trellis-agent` header and a `mcp.tool.target == "tendril"` allow rule. Agents see one MCP server, Trellis's, with the broker's tools and Tendril's tools side by side. Tendril listens on the host's `tr-mcp` address on its own port, as the broker does on 3100.
2. **A sudoers entry for the Tendril user** to run the agent-facing `trellis` subcommands with `--as`, the same entry the broker has.
3. **Tags at spawn** (`--tag goal=G-12`). ADR 0032 plans these as labels. The operator chose the name tags, which also keeps them apart from the Docker labels Trellis already sets (`trellis.role`, `trellis.profile`). Tendril uses them to add up cost per goal from the gateway's log.
4. **Runs that survive a Tendril restart.** `trellis run --json` already streams pi's events, but pi exits when its reader goes away. `trellis run <agent> --json --id <run> --from <line>` starts the run detached with its log on the state volume, and the same command reattaches. pi exits 0 even when the model call fails, so Tendril reads success from the last assistant `message_end`. Research: `docs/research/live-output.md`.
5. **A gardener container kept between runs.** Destroying an owner destroys what it owns (ADR 0032), so a gardener must not be destroyed while its sprouts run. The simplest fix is to stop it between runs and not destroy it. ADR 0018 (persistent home) is not needed, because the journal holds the gardener's memory.

Trellis can also drop two planned items. The mailbox and the message triggers from ADR 0032 are covered by comments and wakes in Tendril. I recommend Trellis waits to build them until something other than Tendril needs them.

## Stack

**Backend in Rust.** The domain is a pair of state machines plus a dispatcher. Rust enums make illegal states fail to compile, and `match` must handle every variant. The cost is compile time and slower iteration on glue code. agentgateway, which Trellis already runs, is also Rust.

| Need | Crate |
|---|---|
| HTTP, SSE for the live feed | `axum`, `tokio` |
| SQLite, with queries checked at build time | `sqlx` |
| MCP server | `rmcp`, the official Rust SDK |
| TypeScript types from the Rust types | `ts-rs` |
| Frontend files inside the one binary | `rust-embed` |
| Logs | `tracing` |

One binary, `tendril serve`, holds the server, the dispatcher, the wake scheduler, and the UI. It listens on `127.0.0.1` only.

You reach the UI over Tailscale (operator, 2026-12-20). `tailscale serve` proxies the tailnet's HTTPS address to `127.0.0.1`, so Tendril opens no port to the LAN and needs no TLS certificate of its own. Another service on the host holds port 443. Tendril was first served on 8443. On 2026-12-21, `tailscale serve status` showed it on 7443 instead, at `https://<host>.<tailnet>.ts.net:7443`. The live feed works through it (operator, 2026-12-21).

Tendril has no login page. `tailscale serve` adds a `Tailscale-User-Login` header to each request, and `tendril serve --allow-login <login>` (repeatable, required) accepts a request, to the API or the UI, only when that header names an allowed login. Any other request gets 403. Tendril trusts the header because it listens on loopback alone, where only `tailscale serve` can reach it. Tailscale's `addTailscaleIdentityHeaders` deletes every copy of the header a client sent before it proxies, even when it sets none, as for tagged devices (read in source on Tailscale's main branch; the host runs 1.106.6). `TODO`: confirm it on the host, as in 2b's check.

Tagged devices get no identity header, so they cannot open the UI.

### Frontend

React with Vite and TypeScript (operator, 2026-12-20). SvelteKit and Leptos were the other options.

| Need | Library |
|---|---|
| Server data and the live feed | TanStack Query, updated from an `EventSource` on the SSE endpoint |
| Routes | TanStack Router |
| Task graph | React Flow (`@xyflow/react`) |
| Types shared with the backend | generated by `ts-rs` into `web/src/api/`, never written by hand |

`vite build` writes `web/dist/`, and `rust-embed` puts it in the binary. In development, the Vite dev server proxies `/api` to `tendril serve`.

## The web UI, first version

The main loop is short. You write a goal. The gardener plans tasks. Sprouts do them. You review and steer. Every screen serves that loop.

- **Inbox.** Questions for you, tasks in `Review`, and failed tasks. This is the home screen, because it is where your attention is needed.
- **Goals.** Each goal with its state, its gardener, open and running task counts, and cost so far.
- **Goal page.** The charter, the journal, the task graph, and the comment thread, which is the chat with the gardener.
- **Task page.** The brief, the live transcript while it runs, the branch and the PR, the report, and the comments.

Kanban, cost charts, and editing grants wait until the loop works end to end.

## Build order

Each phase ends in a check you can run. `scripts/check.sh` runs every automated check.

| Phase | State |
|---|---|
| 1. Tracker core | Built 2026-12-20 |
| 2. Read-only UI with a live feed | Built 2026-12-20. Running on the host behind Tailscale since 2026-12-21. |
| 2b. Login check | Built 2026-12-21. The host check is open. |
| 3. Agents reach Tendril | 3a built 2026-12-21. 3b waits on the host: Trellis deployed with `TENDRIL_USER`, and a profile with `grants.tendril`. |
| 4. The dispatcher | Built 2026-12-21 against a fake Trellis host. The host check waits on the Trellis deploy. |
| 5. Gardeners | Built 2026-12-21 against a fake Trellis host. The host check waits on the Trellis deploy. |
| 6. Review and the inbox actions | Built 2026-12-21. Landed before the 2b host check, which still has to pass before the actions are deployed. |

1. **Tracker core.** Types, SQLite schema and its first migration, both state machines, the ready query, and the HTTP API. Check: tests drive the API through a goal with three tasks, one blocking the others, and assert the ready set at each step.
2. **Read-only UI with a live feed.** Inbox, goals, goal page, task page. Check: a change made through the API appears in an open browser without a reload. A Playwright test does this against the real binary.
   - **2b. Login check.** `tendril serve --allow-login <login>`, repeatable. Every request needs a `Tailscale-User-Login` header that names an allowed login, or it gets 403. Check: tests for an allowed login, another login, and no header. On the host, confirm that `tailscale serve` replaces a `Tailscale-User-Login` header sent by the client. This must land before phase 6, which adds actions that change state.
3. **Agents reach Tendril.** Tendril's MCP server, then Trellis changes 1 and 2.
   - **3a. The MCP server** in Tendril. It reads the caller from `x-trellis-agent`. A gardener may read and edit its own goal's tasks and journal, and comment. A sprout may read its own task, comment on it, ask a question, and propose a task under its goal. Every other call is refused. Check: tests that send requests with the header as the gateway will, one per rule, including a refusal for each role.

     Built as `tendril serve --mcp-listen <addr>`, a second listener that serves only `/mcp`, with no login check and none of the operator's API. On the host it is `<gateway-ip>:3101`, the `tr-mcp` address. A caller is a gardener when a goal that is not closed names it in `gardener`, and a sprout when a `Running` task names it. `--mcp-listen` refuses `0.0.0.0` and `::`, because anyone who reaches the port can name any agent. Unique indexes keep each name to one goal and one running task. The tools are `read_goal`, `set_journal`, `create_task`, `accept_task`, `cancel_task` and `answer` for gardeners, `ask` and `propose_task` for sprouts, and `read_task` and `comment` for both. A refusal is a tool error, so the agent reads why. `tests/mcp.rs` has the check.
   - **3b. On the host.** Check: a pi agent lists its task and posts a comment through the gateway, and the comment shows the agent's name, which came from the gateway.
4. **The dispatcher.** Trellis changes 3 and 4. Check: a task the operator files under a goal runs on the host from `Open` to `Review`, with a branch on GitHub and a live transcript in the UI. Restarting Tendril during the run leaves one sprout and not two.

   Built as `tendril serve --trellis '<command>'`, with `--principal` (default `td`), `--repo <name>=<url>` (repeatable) and `--max-sprouts` (default 2). Without `--trellis`, Tendril runs no sprouts.
   - **Runs.** Each sprout gets a row in `runs`, which moves `Claimed`, `Spawned`, `Settled`, `Destroyed`. The claim and the row are one transaction. After a restart, each run resumes from its stage. `trellis status --json` says whether the gardener and the sprout exist, and a spawned run is reattached with `--from` the first line Tendril has not stored. The log is in `run_lines`, minus `agent_end`, which repeats the whole transcript.
   - **Names.** The goal's gardener is `td-g<goal>`, spawned by `td` when its first task runs, and kept. It does nothing until phase 5. The sprout is `td-g<goal>-t<task>`, spawned by the gardener and destroyed after each run.
   - **The branch.** The sprout clones the task's repo through the gateway (its `grants.git`) and pushes to `td/g<goal>-t<task>`, which the prompt names. Every sprout on a task uses the same branch, so a sprout after a question picks up where the last one stopped. Tendril runs `git ls-remote` on the `--repo` URL before the run and after it, and only a branch head that moved counts as a push, since after a send-back or an answer the branch already exists. Tendril's user must be able to read the repo.
   - **Outcomes.** A run that exits 0 with a final `stopReason` of `stop` goes to `Review` if the branch exists, and fails if it doesn't. A task with no repo is `Done`, with the sprout's last message as its outcome. A run that ended otherwise, was lost, or was refused fails the task with the reason. If the task left `Running` during the run (the sprout asked a question, or the operator cancelled), the outcome changes nothing. The sprout's last message is posted as its comment.
   - **Cancel.** When the operator cancels a running task, Tendril runs `trellis run --id <run> --cancel`, then destroys the sprout. A run whose task was cancelled before it started is never started.
   - **Transcript.** The task page shows each run's messages, tool calls, tool results and exit, polled from `/api/runs/<run>/lines` while the run is live. It shows whole messages, not the live token stream.
   - **Checks.** `tests/dispatch.rs` runs the dispatcher against `tests/fixtures/fake-trellis-host`, which keeps agents and detached runs on disk the way Trellis does, and a real git remote. The tests cover review, restart mid-run, no repo, no push, model error, cancel before and during a run, a question and its answer, a refused spawn, and the sprout cap. `web/e2e/dispatch.spec.ts` runs the binary with `--trellis` on the fake host and watches the transcript fill in.
5. **Gardeners.** Wakes, the journal, and chat. Trellis change 5. Check: a goal with the charter "add a `--version` flag to Trellis" produces tasks, runs them, and answers a comment.

   Built in the dispatcher's loop, so gardener spawns never race the sprouts' spawns.
   - **What wakes a gardener.** The goal is created or resumed. The operator comments on the goal or one of its tasks. A task under the goal is created by someone else (an operator task, a sprout's proposal), asks a question, goes to review, ends, fails or is cancelled. Nothing the gardener did itself wakes it, and neither does a claim, which follows every task it creates. A goal with a `schedule` (a number and a unit: `30m`, `6h`, `1d`, `1w`) also wakes once a period has passed since its last wake. Paused and closed goals don't wake.
   - **A wake.** A row in `wakes` fixes the digest as the goal's events in `(after_seq, through_seq]`. The next wake starts after `through_seq`, so events that arrive during a wake go into the next one, and a restart reattaches to the same wake (`w<n>` in Trellis) with `--from`. Tendril runs `trellis --as td run td-g<goal>`, with a prompt of the charter, the journal, the task list, the digest, and how to act. Operator text goes in as is; text an agent wrote goes in quoted. Titles appear unquoted in the task list, so a title must be one line with no control characters. The gardener acts only through the MCP tools. Its run's end marks the wake ended or failed. A failed wake, including one Trellis refused, is recorded on the goal and not retried by itself. The next wake, which new events trigger, reads its digest from after the last wake that ended ok, so nothing a failed wake missed is lost.
   - **The journal** is the gardener's memory. The prompt asks it to rewrite the journal before it stops.
   - **Chat** is comments on the goal. The digest asks the gardener to reply with `tendril_comment`.
   - **Closing a goal** destroys its gardener once none of its sprouts or wakes is live, and clears `gardener`.
   - **Flags.** `--sprout-profile` (default `sprout`) is the profile the gardener is told to give its tasks. The prompt also lists the `--repo` names.
   - **UI.** The goal page shows each wake's transcript, with the same view as a sprout's run.
   - **Checks.** `tests/dispatch.rs` covers the first wake, the gardener's own actions not waking it while its tasks' endings do, a comment during a wake going in the next one, a restart mid-wake, a failed wake, pause, resume and close, and the schedule. `garden.rs` unit tests cover the digest's quoting and the prompt.
6. **Review and the inbox actions.** Approve, reject with a comment, and answer a question from the UI.

   Built. The inbox and the task page offer what each state allows: answer a question to the operator, approve a review (`Finish`) or send it back (`Reject`, a new command from `Review` to `Open` with a comment), accept or decline a proposed task, and cancel. The next sprout on a sent-back task continues on the same branch, with the comment as the changes to make. Goals take comments and can be paused, resumed or closed. Writes need a JSON body, which a page on another site cannot send through the browser without a CORS preflight that Tendril never answers. `tests/api.rs` pins that. `web/e2e/actions.spec.ts` drives every action in a browser.

### Next steps

1. **2b on the host.** Restart Tendril with `--allow-login <your login>`. It will not start without one. The first start also runs migration 0003 on the live database. `scripts/seed.sh` now takes the login as a second argument, and the Vite dev server sends `TENDRIL_LOGIN` (default `dev@localhost`), so start a dev Tendril with that login. Then, as a forgery check, start a second Tendril with only `--allow-login forged@example.com` behind a spare `tailscale serve` port, and curl it with `-H 'Tailscale-User-Login: forged@example.com'`. A 403 means Tailscale replaced the header. Both steps need `sudo tailscale serve`.
2. **Deploy Trellis** with `TENDRIL_USER` and `TENDRIL_PRINCIPAL` set, add the principal with `trellis principal add td <profile>`, and give a test profile `grants.tendril`.
3. **3b on the host.** Run Tendril with `--mcp-listen <gateway-ip>:3101` and `--trellis` (step 4). Create a goal: Tendril spawns its gardener and wakes it, and the gardener should read its goal and post a comment through the gateway. rmcp checks the `Host` header against the listen address. The tests send exactly that, so if the gateway sends another `Host`, every call fails here first.
4. **Phase 4 on the host.** After step 2, give the gardener profile a `spawn` grant for the sprout profile, and the sprout profile `grants.git` for the test repo and `grants.tendril`. Restart Tendril with `--trellis 'sudo -n -u trellis /usr/local/bin/trellis' --repo <name>=https://github.com/<owner>/<repo>`, and make sure Tendril's user can `git ls-remote` that URL. File a task with that repo, watch it reach `Review` with the branch on GitHub, then restart Tendril during a second task's run and check that `trellis status` shows one sprout. Trellis's own host TODOs for ADR 0042 (gVisor, `setsid`, `flock`, a pty from sudo) are checked by this step too.
5. **Phase 5 on the host.** File the check's goal ("add a `--version` flag to Trellis") with no tasks. Watch the gardener plan tasks, the sprouts run them, and the gardener reply to a comment. The gardener profile needs `grants.tendril` and a `spawn` grant for the sprout profile. `docs/trellis-changes-needed.md` lists every grant and every Trellis behaviour Tendril relies on.
6. **Later: conversation between gardener and sprout.** The operator chose fixed branch names on 2026-12-21, and expects to rework how a gardener and a sprout talk back and forth. Today a sprout asks, exits, and a new sprout gets the answer in its prompt.

## Decisions for the operator

The operator accepted the Trellis changes above on 2026-12-20, including waiting on the mailbox and message triggers. `docs/trellis-handover.md` is the brief for the Trellis agent. The operator passed it on, and all five changes were merged in Trellis by 2026-12-21. Whether they are deployed on the host is not checked: `/etc/trellis` is not readable without sudo.

