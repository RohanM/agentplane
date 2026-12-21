# grill-me: upstream

- Source: https://github.com/mattpocock/skills, `skills/productivity/grill-me/SKILL.md`
- Commit: 0cf239c83ccd814b53e8d526dd7bef0e9a49aca3 (2026-12-16), copied 2026-12-16
- Licence: MIT, copyright Matt Pocock (`LICENSE`, the upstream repo's licence file)

## Local changes
- Frontmatter: added `license: MIT (see LICENSE)`.
- "Call the Skill tool with "grilling"" became an instruction to read `../grilling/SKILL.md`. pi has no
  Skill tool: it loads a skill by reading its `SKILL.md`. The whole library is in the image, so the file
  is there even when a profile lists only `grill-me`.
- Not copied: `agents/openai.yaml` (Codex metadata; pi ignores it). Its `allow_implicit_invocation:
  false` matches the skill's own `disable-model-invocation: true`: it loads only through
  `/skill:grill-me`.
