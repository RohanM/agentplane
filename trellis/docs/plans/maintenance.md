# Maintenance plan

Date: 2026-12-18 · Status: **done 2026-12-18**, except item 12 (deferred to the broker). From a review of the whole repo for maintainability. Each finding is
marked **verified** (read in the code or run) or **inferred**. Line numbers are as of commit 6597dcb plus
the skill-library work then uncommitted; they drift, so search for the quoted code.

The foundations are sound. The cost has moved to three places: drift between copies of the same fact
(docs, profile field lists, ZeroClaw templates), a profile schema that accepts any key, and concurrency
gaps that matter once ADR 0032's broker calls `agentctl`. Nothing here needs a rewrite; most of it is
deletion and a few small fixes.

## Done

| Item | Commit |
|---|---|
| 1, 2, 3 (P0) | e0da3a3 |
| 4 git housekeeping | branches merged and deleted, 2026-12-18 |
| 5, 6a, 8 (render.py) | 2314b3b, 925017a, 4e26870, 9ba3a95. `sealed.yaml` deleted; the exception is `RenderError` (it covers more than profiles); `memory` isn't parsed to MiB until something compares it. |
| 6b, 7, 9, 10, 11, 16 (agentctl) | b9f8d03, 51f645b, 3ad1f78, 0557315, 92c9788, 46b79b5; lock recorded in ADR 0027 (36d3cfa) |
| 6c, 13, 14, 15 (tests, docs) | 68eb461, 0b3bf55, 4912153, b66780f. Item 14 has no Claude-token exception: the token is passed as an environment variable, never mounted. |
| 12 | Deferred: `run --timeout`, `--as` and exit codes wait for the broker's design (ADR 0032 step 3). |

Still to do on the host (the operator; unit tests can't prove these):
- First `sudo ./install.sh --check`, then `sudo ./install.sh`: agentctl runs from `/opt/agentplane`, so
  every check below tests the installed copy. Installing also tests item 3 (only tracked files reach `/opt`).
- `sudo tests/smoke.sh scratch-agent`: the key works straight after spawn without the old `sleep 2`,
  destroy revokes it. A `.smoke-*.lock` file left behind is expected. Not `--profile web`: it has the
  Telegram channel, and while `assistant` holds the one bot, render refuses a second (ADR 0024).
- `agentctl recreate` each existing agent: it should succeed and write `agents/<name>/kind`. Recreating
  `assistant` is the ZeroClaw check.
- `sudo tests/smoke.sh gateway-swap`, and `kill-all --allow-kill-all`: `up gateway`, resume and recreate
  under the single exit trap.
- `agentctl destroy x` twice at once: the second is refused ("is working on agent x").
- After `agentctl ps` and `notify`, nothing new is left in `/tmp`.
- The deploy steps and host checks in README's "On the host" table (from the closed self-hosting plan).

## Keep

- **agentctl's boundary** (verified): fixed subcommands, validated names, task text, archives, bundles
  and notify bodies only on stdin, secrets passed to docker as `-e NAME`. destroy, recreate,
  `up gateway` and kill-all are written to survive a crash part-way through.
- **render.py** (verified): every substituted value is checked against a regex, each placeholder must
  appear exactly once, MCP access defaults to deny.
- **Pinning** (verified): downloads checksummed, base images pinned by digest; image tags hash the build
  context and build args, so any change rebuilds.
- **Tests** (verified): asserting the argv that docker and sudo receive is right for this repo; stubs fail
  closed; `tests/runner.py` earns its place. 196 tests, 78–82 s over 3 runs, no flakes.
- **orchestrate** (verified): has merged real work twice; nonce-delimited, strictly parsed verdict;
  `status --json` schema 1 is tested from both sides.
- **ADRs**: dated, with status and cross-linked amendments; SECURITY.md ties each claim to an ADR.

## P0: cheap fixes for real bugs

1. **Reload check can report a false failure** (verified). `lib/agentctl/gateway.sh:88` pipes
   `docker logs` into `grep -q` under `pipefail`; if the gateway has logged more after the match, the
   pipeline returns 141 and spawn dies part-way with "didn't reload". Fix: `grep … >/dev/null`.
2. **The tests' invariant checks miss `--flag=value`** (verified). `opt()` in `tests/test_agentctl.py`
   matches only `--flag value` as two words, and the `--privileged` check only the bare word, so
   `--network=host` or `--cap-add=SYS_ADMIN` would pass. Fix: split on `=` at the top of
   `assert_invariants`; add a test that feeds equals-form argv and expects a failure.
3. **install.sh copies untracked files to /opt, world-readable** (verified). The rsync in `install.sh`
   excludes a few paths but not `.gitignore`'s `secrets/`, `*.key`, `*.secret`; anything left under
   `images/pi/` also lands in the agent image. `--exclude site` (no leading slash) drops any path named
   `site`. Fix: `rsync --files-from=<(git -C "$REPO_DIR" ls-files)`.
4. **Git housekeeping.** Done 2026-12-18: every branch merged into main and deleted.

## P1: subtract before ADR 0032 adds grants

5. **Delete profile keys nothing reads, then reject unknown keys** (verified). render.py never reads
   `runtime`, `autonomy`, `telegram_token`, `fetch_domains` or `tools.*`. The real ZeroClaw tool policy is
   in `profiles/templates/*.config.toml` and has drifted from the profiles: `web.config.toml` enables
   `spawn_subagent` and `delegate`, which `web.yaml` never mentions. A typo such as `grant:` passes
   silently today; under 0032 the no-escalation check would compare an incomplete picture of an agent's
   power. Fix: delete the dead keys, then make `load_profile` reject unknown keys at every level.
6. **Delete unreachable code and data** (verified):
   - ZeroClaw's Claude Code path. render.py refuses `claude_code.enabled` for non-pi profiles, so
     `CLAUDE_BLOCK_RE`, `CLAUDE_TOOL_RE`, the `@CLAUDE_CODE_*` template blocks and `allowed_tools` in
     `web.yaml`/`sealed.yaml` never run.
   - `profiles/sealed.yaml`: render.py refuses its `mcp_tools`, so it can't be spawned. Delete it, or keep
     it on purpose with `mcp_tools: []`.
   - `orchestration/seed.json` (630 lines) and `--seed` in `tasks-setup`: loaded once, plan done.
   - The `stats`, `backup` and `restore` stubs in agentctl's usage and dispatch.
   - `sleep 2` in spawn (`lifecycle.sh`): the confirmed reload made it redundant.
7. **One list of profile fields** (verified). The `P_*` variables are declared in three places in bash
   (`agents.sh`, twice in `lifecycle.sh`) and one in render.py; adding `P_SKILLS` touched all of them, and a
   missed `local` leaks a global. Fix: one associative array, filled by `load_profile`.
8. **render.py raises instead of exiting** (verified). It uses `sys.exit` for control flow and `cmd_ps`
   catches `SystemExit`. 0032's static check must report every bad profile, not the first. Fix: a
   `ProfileError` turned into an exit code in `__main__`; parse `memory` to MiB once at load.

## P2: before the broker calls agentctl

9. **Per-agent lock** (verified by reading). spawn writes `token.new` before taking `gw_lock`. Two spawns
   of one name can leave the first agent registered with the second's key; recreate against destroy has
   the same shape. Fix: `flock` on `$AGENTS_DIR/.<name>.lock` in spawn, recreate and destroy.
10. **Record an agent's kind at spawn** (verified). destroy works out the kind from the current profile
    YAML, so an edited or deleted profile makes it stop the wrong unit. Each lookup starts render.py
    (about 0.3 s per agent in `status --json`). Fix: write `$dir/kind` at spawn and read it, falling back
    for agents spawned before the change.
11. **One EXIT trap** (verified). Seven commands each `trap … EXIT`, replacing the last;
    `gateway.sh` already works around it in `up_gateway`. Fix: one dispatcher trap in `bin/agentctl`.
12. **`agentctl run --timeout`** (inferred). Killing the docker client doesn't stop pi inside the
    container, so an untimed run keeps spending budget. With it: parse `--as` once in `bin/agentctl`, and
    distinct exit codes for usage, denied and not found. Reserve the name `owner` (0032 uses it in grants).

## P3: tests and docs that catch drift

13. **Offline firewall test** (verified: `web-firewall.sh --dry-run` runs without root). ADR 0022 rates
    the firewall as the highest risk and no test touches it.
14. **No agent container mounts anything under secrets** except the Claude token for Claude Code
    profiles. Only the gateway's mounts are checked today.
15. **Cut the docs down** (verified):
    - Delete `docs/phase0/` (and its shellcheck exclusion in `tests/run.sh`), `docs/plans/next-session.md`
      (it holds personal details `docs/publishing.md` flags) and `docs/plans/open-questions.md`, after
      moving any answer not yet in an ADR into it.
    - Cut architecture.md's Phase 1–4 plan text down to what exists, linking the ADRs. The stale lines live
      there: `host/setup-host.sh` (doesn't exist), the Telegram route as undecided, "profiles refuse
      `claude_code.enabled: true`" (wrong for pi), "each agent's Claude Code subscription token".
    - ADR status lines say only proposed, accepted or superseded; track what has run on the host in one
      place. 11 ADRs carry "not yet run on the host", and some are wrong. Add "Amended by 0031" to 0022.
    - Remove the stale TODO in `gateway/config.template.yaml` about the Telegram TLS route.
16. **Test that README's agentctl command list matches `bin/agentctl`'s dispatch.** The written rule has
    already failed to keep its three copies in step.

## Not now

- **Refactoring `orchestration/`.** It works, isn't installed, and 0032 retires it. Freeze it; fix only
  what bites in real runs. When the broker lands, two parts become primitives: `run` with a timeout, and
  sending a set of branches in (the counterpart of `bin/agent-fetch`).
- **Merging the two ZeroClaw templates, apt pinning via a snapshot date, splitting `tests/smoke.sh`, a
  shared test-helpers module.** Real, but none pays yet; do each when the file is next touched.
- **Replacing runner.py with pytest, or speeding up the suite.** 73% of run time is `bd` start-up in the
  orchestrate tests (measured); running a subset by name is already the fast loop.
