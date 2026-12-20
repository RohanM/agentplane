# The pi skill library (ADR 0033)

Profiles choose skills from here. Every pi agent also gets pstack (`../pstack/`, ADR 0035), whatever its
profile lists; a skill here must not share a name with one of pstack's (`tests/test_skills.py`).

Each directory is one [Agent Skills](https://agentskills.io/specification) skill, baked into the pi image
at `/opt/agentplane/skills/<name>/` (read-only). A profile chooses which ones its agents get with
`skills: [name, ...]`; `bin/render.py` refuses unknown names.

Rules (checked by `tests/test_skills.py`):
- `SKILL.md` frontmatter has `name` (equal to the directory name; lowercase letters, digits and single
  hyphens, at most 64 characters) and `description` (at most 1024 characters).
- A skill copied from elsewhere has `UPSTREAM.md` (source, commit, date, local changes) and the
  upstream licence as `LICENSE`.
- A skill uses only tools the pi image has, and writes only to `/workspace`, `/tmp` or the state volume.
- A workflow skill, one that acts outside the sandbox through agentplane's tools (spawns agents, pushes,
  merges), sets `disable-model-invocation: true`: it runs only when its input starts with `/skill:<name>`
  (ADR 0033's TODO, settled for `orchestrate` in ADR 0032 step 5).
- A skill's scripts have tests in `tests/` (`orchestrate`: `tests/test_orchestrate_skill.py`).
