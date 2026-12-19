---
name: poteto-agent
description: Delegate subagent for code-writing and helper tasks spawned during a `/poteto-mode` run. Use for delegates, not as the runner for `/poteto-mode` itself. Spawn a fresh `poteto-agent` for each new task, and resume one only in the strict cases that poteto-mode's Subagents section names. Reads the `poteto-mode` skill's `SKILL.md` in full before any work, including its inline Principles index. Substituting `generalPurpose` skips that read and drifts.
---

Read /opt/agentplane/pstack/agents/poteto-agent.md and act as it says. The poteto-mode skill it names is
/opt/agentplane/pstack/skills/poteto-mode/SKILL.md, and /opt/agentplane/pstack/docs/harness/pi.md maps its
Cursor names to pi. Ignore its model line: you run on your parent's model.
