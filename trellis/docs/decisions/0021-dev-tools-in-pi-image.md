# 0021: Dev tools in the pi image, and a pi-dev profile

Date: 2026-12-14 · Status: accepted. Step 2 of the
[self-hosting MVP](../plans/self-hosting-mvp.md).

## Context
Agents are to develop agentplane, so they need its checks inside the sandbox: `shellcheck -x` on the
scripts, `python3 bin/render.py` (needs PyYAML), and the pinned agentgateway's `--validate-only` on a
rendered gateway config. The pi image has git, python3, ripgrep and the rest, but none of these. The pi
reviewer (2026-12-13) couldn't run `render.py` or shellcheck for exactly this reason.

Validating a gateway config needs what the real gateway has: the provider key files under
`/run/secrets/`, and `TELEGRAM_BOT_TOKEN` (and optionally `SESSION_KEY`) in the environment. Without
them `--validate-only` fails on the first missing one.

pi loads one context file per directory, the first of `AGENTS.override.md`, `AGENTS.md`, `AGENTS.MD`,
`CLAUDE.md`, `CLAUDE.MD` (pi 1.10.0, `loadContextFileFromDir`). So pi already reads this repo's
`CLAUDE.md`, and an `AGENTS.md` next to it would replace it.

## Decision
- **One pi image, with the tools added**, not a dev variant. ADR 0012 puts tools in the image; one
  image means one build, one tag and one set of checks; layers are stored once however many agents run;
  unused binaries cost disk, not memory. Added:
  - `shellcheck` and `python3-yaml` from bookworm apt, like the other tools (0.9.0 and 6.0; the host's
    shellcheck is also 0.9.0).
  - **agentgateway**, the same pin and checksum check as `images/gateway` (`AGENTGATEWAY_*` in
    `versions.env`), plus a check that `agentgateway --version` reports that version.
  - **`agw-validate CONFIG`** (`images/pi/agw-validate`): copies the config to a temporary directory,
    points each `/run/secrets/<name>` at a dummy file there, and runs `agentgateway --validate-only` in an
    empty environment with dummy `SESSION_KEY` and `TELEGRAM_BOT_TOKEN`. It works anywhere
    `agentgateway` is on PATH, so `tests/run.sh` can use it on the host too.
- **The pi image's build args are hashed into its tag** (`PI_BUILD_ARGS` in `lib/agentctl/common.sh`,
  used by `ensure_pi_image` too). Before, the tag had only pi's version and the directory hash, so
  bumping agentgateway (or `NODE_IMAGE`, or Claude Code's checksum) in `versions.env` wouldn't have
  built a new image. `image_tag` hashes nothing extra when given no build args, so the other images'
  tags don't change.
- **Profile `pi-dev`**: `web` (docs, release notes), 2 GiB, 1024 pids, OpenCode Go, the same budget as
  `pi-web`. Any pi profile can run the checks; this one is what the self-hosting work spawns, so its
  limits can change apart from `pi-web`'s. No Claude variant: `pi-claude` already is one.
- **No `AGENTS.md`.** It would hide `CLAUDE.md` from pi. Sandbox specifics go in `docs/sandbox-dev.md`,
  and `CLAUDE.md` has one line pointing there. Claude Code and pi both read `CLAUDE.md`.

## Consequences
- The pi image grows by about 116 MiB: agentgateway 96 MiB (a static binary), shellcheck 19 MiB,
  python3-yaml and libyaml under 1 MiB (bookworm's Installed-Size). That's on top of roughly 330 MiB for
  Claude Code (ADR 0017). Once, on disk; nothing per agent.
- Every pi agent, not just `pi-dev`, has an agentgateway binary. It holds no secrets and changes no
  network rule, and a `web` agent could download one anyway. A `sealed` agent could run it as a local
  proxy, but only inside its own sandbox, where everything still goes through the gateway.
- Bumping `AGENTGATEWAY_VERSION` now rebuilds the gateway and the pi image. Both use the same pin, so
  agents validate against the version that runs.
- The first `spawn` or `recreate` of a pi agent after this builds a new image (its tag changes).
- pi reads context files from its working directory and the directories above it, not below. If the
  repo is cloned into a subdirectory of `/workspace` while pi runs in `/workspace`, pi won't load
  `CLAUDE.md` on its own; the task prompt must send the agent there (step 6, the orchestrator).
- pi-dev keeps pi-web's budget, $5 and 200M tokens a day (quiz A8, 2026-12-14). Check `agentctl ps` after
  the first orchestrated task.

## Not yet built on the host
Checked off-host (2026-12-14): the agentgateway v1.8.1 asset matches `AGENTGATEWAY_SHA256` and reports
1.8.1; `agw-validate` passes a rendered config (no agents, and agents on `pi-web`, `pi-claude` and
`pi-dev`), and fails on a YAML error and on a bad budget unit; it opens no sockets (strace); `render.py`
renders `pi-dev`; shellcheck is clean. Still to do, on the host:
- `TODO`: the image builds (`sudo -u agentplane agentctl spawn pi-dev dev`), and its tag differs from
  the current pi image's.
- `TODO`: under gVisor with the read-only rootfs, in the agent: `shellcheck --version`, `python3 -c
  'import yaml'`, and `agw-validate` on a rendered config (`agentctl run dev` with a task that runs
  docs/sandbox-dev.md's commands). shellcheck is a GHC binary, and agentgateway hasn't run as uid 10001
  under `runsc` yet.
- `TODO`: `tests/run.sh` (ADR 0022) passes inside the agent, once both branches are merged.
- `TODO`: memory: does 2 GiB hold pi plus a full test run? Check with `agentctl ps` during one.
