# 0033: A standard skill library for pi agents

Date: 2026-12-16 · Status: proposed. Builds on 0032 (workflows live in skills), 0012 (its "Not yet: pi packages" item,
for skills only) and 0017.

## Context
ADR 0032 decides that workflows (orchestrate, review, merge, pipelines) live in agent skills, not in
agentplane. agentplane provides primitives. So agents need a common set of skills, reviewed and versioned
like the rest of the plane. Today nothing provides one: `images/pi/package.json` pins only pi and
pi-claude-bridge.

**pi 1.10.0** (docs in the npm tarball, `docs/skills.md`, `docs/packages.md`, `docs/security.md`, read
2026-12-16):
- **Format.** pi implements the [Agent Skills spec](https://agentskills.io/specification). A skill is a
  directory with a `SKILL.md` (frontmatter: `name`, `description`, optional `license`, `compatibility`,
  `metadata`, `disable-model-invocation`), plus whatever `scripts/`, `references/` and `assets/` it needs.
  Names are `[a-z0-9-]`, at most 64 characters; descriptions at most 1024.
- **Progressive disclosure.** At startup only each skill's name, description and path go into the system
  prompt. The model reads `SKILL.md` when a task matches, or when told to with `/skill:name`.
- **Where pi finds skills:**
  - `<agent-dir>/skills/` (for us, the state volume, which the agent can write to);
  - `~/.agents/skills/` (for us, the tmpfs HOME);
  - `settings.json` `skills: [...]`;
  - `--skill <path>` (repeatable);
  - packages (`pi.skills` in a `package.json`, or a conventional `skills/` directory).
- **Project skills need project trust.** Project skills (`.pi/skills`, `.agents/skills` from the working
  directory up to the repo root) load only if the project is trusted. In `--print`/JSON/RPC mode with the
  default `defaultProjectTrust: "ask"`, they're skipped.
- **Loading quirks.** A malformed `SKILL.md` or a missing description is skipped with a warning. On a
  name collision the first skill found wins, with a warning.
- **Packages need installing.** `pi install npm:…|git:…` installs a package at runtime. That doesn't fit
  `PI_OFFLINE=1` or `sealed` agents.

**[nateberkopec/agent-stuff](https://github.com/nateberkopec/agent-stuff)** (MIT, read at `af3b007`,
2026-12-05), the layout ADR 0012 named:
- **One pi package** with `extensions/`, `skills/` (17 skills), `agents/` (subagent definitions, for
  pi-subagents), `vendor/` and `test/`. Its `package.json` declares `pi.extensions` (an explicit list)
  and `pi.skills: ["./skills"]`.
- **Vendored skills carry their own licences.**
  - Matt Pocock's skills: MIT, in `skills/matt-pocock-skills-LICENSE.txt`.
  - Anthropic's `skill-creator`, `frontend-design` and `webapp-testing`: Apache-2.0, a `LICENSE.txt` in
    each skill, `license: Complete terms in LICENSE.txt`.
  - Code taken from elsewhere has an `UPSTREAM.md` next to it.
  - `tools/lint_agent_skills.rb` lints the skills, and some skills have tests or evals.
- **Many skills are prose only** (`grill-me`, `retro`, `wait-what`, `pr`, `writing-for-agents`,
`domain-modeling`, `deep-research`).
- **Others are tied to Nate's machine.** `dev-env-setup` uses fish and Ruby; `rex` and `printing` drive
  local apps; `webapp-testing` needs Playwright. Our image has none of these.
- **Codex metadata.** Some skills also carry `agents/openai.yaml`, metadata for Codex (e.g.
  `allow_implicit_invocation: false`). pi ignores it.

**pi-claude-bridge 0.13.3** (source in the npm tarball, read 2026-12-16):
- **Same skills as pi.** It forwards pi's whole system prompt, including the skill listing, to Claude
  Code ("Skills are forwarded to Claude Code's system prompt"). Claude Code then reads `SKILL.md` through
  pi's bridged tools. So a Claude-enabled pi agent sees the same skills as a Go-model one.
- **Claude Code's own skills.** The bridge also loads Claude Code's user settings
  (`settingSources: ["user"]`). For us that's `CLAUDE_CONFIG_DIR` on the state volume.

## Decision
- **One library, in the repo: `images/pi/skills/<name>/SKILL.md`.** It's baked into the image at
  `/opt/agentplane/skills/`, on the read-only rootfs.
  - Being under `images/pi/`, any change to a skill changes the image tag and triggers a rebuild (ADR
    0014). The library is versioned with the image, with no new pin in `versions.env`.
  - The directory is the `skills/` of the agentplane pi package that ADR 0012 plans. When extensions or
    subagent definitions arrive, they go alongside it, with a `package.json` `pi` manifest, after
    agent-stuff's layout. A library with only skills doesn't need the manifest.
- **Format: the Agent Skills spec, kept portable.**
  - `name` equals the directory name.
  - A `description` that says what the skill does and when it applies.
  - `compatibility` names any tool the skill needs beyond the pi image's. A skill may use only tools
    the image has (bash, python3, git, jq, rg, fd, curl, shellcheck): no fish, Ruby or Playwright unless
    a later ADR adds them to the image.
  - Scripts run relative to the skill directory and write only to `/workspace`, `/tmp` or the state
    volume. The skill directory itself is read-only.
- **Two sources, both reviewed like code:**
  - **Our own skills**, written here. The workflow skills go here, built on agentplane's primitives
    (e.g. orchestrating one task, ADR 0026; review and merge, ADR 0030).
  - **Vendored skills, copied in rather than installed.** Each is pinned to an upstream commit, recorded
    in an `UPSTREAM.md` in the skill (URL, commit, date, local changes). The upstream licence file goes
    with it. Nothing is installed at runtime: no `pi install`, no npm or git package sources. That works
    in `sealed` mode and under `PI_OFFLINE=1`, and there's nothing to fetch and trust at startup.
- **Each profile picks its skills: a `skills: [name, ...]` list.**
  - If the key is missing, the profile gets none. Only pi profiles may have it.
  - `bin/render.py` checks each name against the regex and against `images/pi/skills/`, and rejects
    unknown names.
  - agentctl passes the list to the container as `AGENTPLANE_SKILLS` (space-separated).
  - `agentplane-pi` checks each name against the regex again, and that `<name>/SKILL.md` exists, then
    adds a `--skill /opt/agentplane/skills/<name>` for each. A bad name stops pi from starting (exit 2)
    rather than being dropped. Nothing free-form reaches pi's command line (CLAUDE.md
    invariant on agentctl).
  - We use `--skill` flags, not settings: `settings.json` lives on the state volume, where pi itself
    writes it, so agentctl doesn't take it over.
  - The same flags reach the interactive session (`pi-loop`), `agentctl run` and the spawn check, since
    all three go through `agentplane-pi`.
- **Agents' own skills stay possible.** pi still finds `<agent-dir>/skills/` on the state volume. An
  agent can write skills there, and they persist until `destroy`. Library skills don't replace them.
  Promoting one into the library means a commit here, through review (ADR 0030 / 0020 bundles).
- **Skills in a repo don't load.** We keep pi's default project trust (`ask`, which means skip in
  non-interactive modes) and save no trust decisions. A repo pulled into `/workspace` doesn't get to add
  skills: they're instructions that can tell the agent to run programs.
- **Checks:**
  - **`tests/run.sh`** (ADR 0022) lints every library skill. `SKILL.md` parses; `name` matches the
    directory and the regex; `description` is present and at most 1024 characters; a vendored skill has
    an `UPSTREAM.md` and a licence file; shell scripts pass shellcheck.
  - **The spawn check** (`agent_check`) also fails if pi warns about a skill, provided `pi --list-models`
    loads skills at all (`TODO` below; until then a malformed skill may pass spawn).

## Built (2026-12-16): the grilling skills as a test batch
- **The skills:** `images/pi/skills/grilling` and `grill-me`, copied from
  [mattpocock/skills](https://github.com/mattpocock/skills) at `0cf239c` (today's upstream). That's
  newer than agent-stuff's copies, which also make `grill-me` call agent-stuff's own `answer` extension.
- **Local changes for pi**, recorded in each `UPSTREAM.md`:
  - `grill-me` reads `../grilling/SKILL.md`, since pi has no Skill tool.
  - `grilling` looks facts up itself "with a sub-agent, if you have one", since our agents have none.
- **Left out: `grill-with-docs`.** It only chains `grilling` with `domain-modeling`, which isn't in the
  library, and whose ADR format differs from ours.
- **Profiles:** `pi-dev` and `pi-claude` both list `[grilling, grill-me]`. That shows one library serving
  a Go-model agent and a Claude one, from the same image.
- **Code:** `render.py` (the `skills` key; `P_SKILLS`), agentctl (`AGENTPLANE_SKILLS` on every pi
  container, including the spawn check), `agentplane-pi` (`--skill` flags) and the Dockerfile (`COPY
  skills`). `images/pi/skills/README.md` has the rules for a skill.
- **Tests:** `tests/test_skills.py` lints the library (spec-only frontmatter fields, name equals the
  directory, description length, `UPSTREAM.md` and `LICENSE` for vendored skills, no symlinks, links
  between skills resolve). It also runs `agentplane-pi` with a stub pi. `test_render` and
  `test_agentctl` cover the profile key and the container's environment.
- **Not yet on the host.** To try it: rebuild the image (`agentctl recreate` on a pi-dev agent), attach,
  run `/skill:grill-me`, and check pi's startup output for skill warnings.

## Built (2026-12-20): deslop
- `images/pi/skills/deslop`, copied unchanged but for the `license` field from cursor-team-kit at the
  commit pstack is pinned to. pstack's `poteto-mode` runs `/deslop` before each commit, and
  `pstack-pi.md` maps it to this skill. `pi-dev` and `pi-claude` list it.

## Consequences
- **Claude agents share the library.** Claude-enabled agents get the same skills through the bridge, so
  we keep one library, not one for pi and one for Claude Code.
- **Workflows change at the speed of image rebuilds.** A skill edit means a rebuild, and `agentctl
  recreate` (ADR 0019) for running agents. That's deliberate (reviewed, reproducible), but slower than
  editing a file on the state volume. Agent-written skills fill that gap.
- **The system prompt grows with each skill listed.** Each one costs a name, a description and a path,
  and changing a profile's list invalidates the prompt cache for its agents. Profiles should list what
  they use, not everything.
- **Scripts in skills run with the agent's full permissions** inside the sandbox, like extensions (ADR
  0012). Review them as code.
- **Licences.** Vendored skills bring MIT and Apache-2.0 notices into the tree. That ties into the
  repo's own licence `TODO` (docs/publishing.md).
- **agent-stuff isn't adopted wholesale.** Further candidates that fit the image as they are:
  `diagnosing-bugs`, `writing-for-agents`, `pr`, `retro`, `wait-what`, `domain-modeling` (its ADR format
  differs from ours) and `deep-research` (it assumes subagents). Most are Matt Pocock's, so copy them
  from upstream. `dev-env-setup`, `rex`, `printing`, `handouts` and `webapp-testing` don't fit without
  image changes.
- **Not decided here:** pi extensions and subagent definitions (`agents/`, pi-subagents), and ZeroClaw
  agents (which don't read Agent Skills).

## TODO (to verify before or while building)
- `TODO`: the order of `--skill` paths and `<agent-dir>/skills/` on a name collision, which decides
  whether an agent can shadow a library skill. Verify: one name in both, then read pi's warning.
- `TODO`: whether `pi --list-models` loads and validates skills. If not, the spawn check needs another
  offline command that does (e.g. `--print` with a stub prompt and `--network none`). Verify by
  spawning with a deliberately malformed skill.
- `TODO`: whether pi-claude-bridge's Claude Code also loads skills from `CLAUDE_CONFIG_DIR/skills`. That
  would be a second, unlisted source on the state volume. Verify: put a skill there and ask a
  Claude-enabled agent to list its skills.
- `TODO`: that `--skill` paths outside the working directory are exempt from project trust, as the docs
  imply. Verify with `agentctl run` on a test agent.
- ~~`TODO`: whether `disable-model-invocation: true` (only `/skill:name` loads it) is the right default
  for workflow skills that should run only when asked, like Codex's `allow_implicit_invocation: false`.~~
  Yes for a workflow skill that acts outside its sandbox (spawns, pushes, merges): `orchestrate` sets it
  (ADR 0032, "Built: step 5"), so it runs only from a `/skill:orchestrate` first line, its rules ahead of
  the untrusted input. A skill that only guides work inside the sandbox can leave it unset.
