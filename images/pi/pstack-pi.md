# pstack in pi (agentplane)

pstack skills use Cursor names. In an agentplane pi agent, read this file once per session, then map each
Cursor name in a skill with the tables below. `<pstack>` is `/opt/agentplane/pstack`, which holds `skills/`,
`docs/`, `agents/` and `README.md` (read-only). If a Cursor field has no row, drop it and say so.

You run in a sandbox: one container, no Cursor, no IDE, often headless (`agentctl run`, nobody watching).
Work autonomously. When a skill says to ask the user, decide yourself, say what you decided, and go on.

## Tools

| Cursor | pi |
| --- | --- |
| `Task` | The `subagent` tool. One task: `agent` and `task`. Several at once: `tasks: [{agent, task}, ...]`, at most 10, of which the agent's profile sets how many run at a time. A sequence: `chain`, where `{previous}` is the last step's output. Each subagent is a separate pi process in this container, with a fresh context, the same tools, skills and model, and no `subagent` tool of its own. |
| `AskQuestion` | Absent. Ask in plain text only when someone is attached; otherwise decide and say so. |
| Open a todolist, or copy steps into the todolist tool | The `todo` tool. |
| Run another pstack skill (`/name` or "the **name** skill") | `read` `<pstack>/skills/<name>/SKILL.md` and follow it. When you tell the user to type it, write `/skill:<name>`. |
| `/deslop` from `cursor-team-kit` | `read` `/opt/agentplane/skills/deslop/SKILL.md` and follow it. Every pi image has it. |
| `Grep`, `Glob`, `ReadFile`, `Shell` | `bash` with `rg` and `fd` (both installed), `read`, `bash`. |
| `StrReplace`, `Write` | `edit`, `write`. |
| MCP tools named in a skill | Only the servers your profile configures (`pi mcp list`). Others are absent: skip the step with the line below. |

## Subagent fields

| Cursor | pi |
| --- | --- |
| `subagent_type: generalPurpose` | `agent: "general-purpose"` |
| `readonly: true`, or `subagent_type: explore` | `agent: "explore"`: only `read`, `grep`, `find`, `ls`. |
| `poteto-agent`, `comment-sicko` | `agent: "poteto-agent"`, `agent: "comment-sicko"`. |
| `model:` (any slug) | Omit. A subagent runs on your own model; the profile chooses it. |
| `run_in_background: true` | Omit. Run independent tasks as one parallel `tasks` call; the call returns when all finish. |
| `environment: "cloud"` or `"local"`, `cloud_base_branch` | Omit. Subagents share this container and its `/workspace`: give each a separate directory or `git worktree` when they edit in parallel. |
| `resume` | Start a new subagent and paste the earlier result into its task. |
| `file_attachments` | List the paths in the task. |
| `agentScope`, `confirmProjectAgents` | Omit. |

## Models and setup-pstack

The profile fixes the model; there are no model roles to configure. `setup-pstack` does not apply: skip it
with the line below. Where a skill picks a model per role, use your own.

## Paths

| Cursor | pi |
| --- | --- |
| `.cursor/skills/`, `~/.cursor/skills/`, `~/.cursor/plugins/` | `<pstack>/skills/` (read-only) |
| `.cursor/rules/*.mdc`, always-applied rules | The repo's `AGENTS.md` or `CLAUDE.md`. |
| `https://github.com/cursor/plugins/blob/main/pstack/<path>` | `<pstack>/<path>` when that file exists. Read the local copy. |
| Transcripts in `~/.cursor/projects/...` | pi sessions under `~/.pi/agent/sessions/`. |

## Cursor-only features

pi has no Cursor Automations, Bugbot, cloud agents, Canvas or browser. When a step needs one, put one line in
your reply, `Skipped in pi: <step>. <reason>.`, then go on. Do not stop or retry. A step that opens a pull
request uses `gh api` REST (never `gh pr`, never GraphQL) and only if your profile grants git push.
