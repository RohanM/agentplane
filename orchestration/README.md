# orchestration

What agents work on, outside agentplane (ADR 0028), run by the operator from their clone. The README's
Layout table describes `bin/orchestrate`, `bin/tasks` and `bin/tasks-setup`.

**Being rebuilt as an agent skill** (ADR 0032 step 5): `images/pi/skills/orchestrate`, run by a `pi-lead`
agent, takes an issue through an implementer and a Claude reviewer to a merged pull request on GitHub, using
only agentplane's primitives (the broker's tools and the git grant). How to run it: the README's
"Agents working an issue". This directory stays, and keeps working, until the skill has run on the host.
