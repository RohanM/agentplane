# 0022: An offline test suite, `tests/run.sh`

Date: 2026-12-14 · Status: accepted. **Amended by 0031:** host smoke tests, `tests/smoke.sh`, for
what needs root, Docker or gVisor; memory and pids limits on helper containers. **Amended by 0037:**
the tracker tests, the `bd` download and `--all` are gone; CI runs `tests/run.sh --strict`.

## Context
Until now every check was ad hoc: `shellcheck` by hand, rendering with fake agents, `agentgateway
--validate-only` with a binary in the gitignored `tmp/`, and stubbed `agentctl` dry runs. The self-hosting
plan (docs/plans/self-hosting-mvp.md, step 3) needs one command that an agent in the sandbox can run on its
own change: no Docker, no gVisor, no sudo, no network, and no new dependencies beyond Debian bookworm
packages (python3 `unittest`, PyYAML, bash, shellcheck, git, coreutils).

### Coverage review (before this ADR)

| Component | Risk if wrong | Tested before | Tested now |
|---|---|---|---|
| `bin/agentctl`, `lib/agentctl/*.sh` | Highest. Runs with docker (root-equivalent). A dropped hardening flag, a secret on a command line (visible in `ps`), an unvalidated name reaching docker or a `sudo systemctl` unit name. | shellcheck; stubbed dry runs by hand. | Stubbed end-to-end: `up`, `down`, `spawn` (pi, pi-sealed, pi-claude, zeroclaw), `recreate`, `destroy`, `reload`, `push`/`pull`/`run`/`attach`, `ps`, `status`; names, reserved names, subcommands. |
| `bin/render.py` | High. Its checks are what make substituting values into configs safe; it builds every gateway key, allowlist and budget. | Rendering with fake agents by hand. | Unit tests: every profile, negative cases, all four commands, the catalog, `ps`. |
| `gateway/config.template.yaml` | High. Auth, model allowlists, budgets, the Telegram route. | `--validate-only` by hand (Phase 0 mocks for behaviour). | Rendered with fake agents for every profile and validated by the pinned binary. Behaviour (401s, 403s) is not: that needs a running gateway (smoke tests). |
| `gateway/model-catalog.json` | Medium. An unpriced model isn't charged against the USD budget. | No. | Catalog validation and the profile check, both ways. |
| `bin/claude-token` | Medium. Handles the Claude token; a bad token stored silently breaks every Claude agent. | No. | Extraction from recorded typescripts, `--stdin`, refusals before sudo, token never in argv. |
| `host/sudoers.d/agentplane` | High. Root commands for agentplane. | `visudo -c` at install. | Every `sudo` call agentctl makes in the tests must match a rule in the file (parsed, regex rules included). |
| `install.sh`, `uninstall.sh` | High (root), but run by the operator, interactively. | shellcheck; run on the host. | shellcheck only. `--check` still needs root and docker (preflight); not tested. |
| `host/firewall/web-firewall.sh` | Highest for `web` agents: the LAN boundary. | Once on the host (2026-12-09, `git show 114da14:tests/firewall-check.sh`). | shellcheck only. Rules need iptables and root. |
| `host/systemd/*` units | Medium (ordering after the firewall, ADR 0010/0016). | On the host. | Not tested. |
| `images/*` (Dockerfiles, pi scripts) | Medium. Checksums of downloaded binaries. | Built on the host. | shellcheck for the scripts; builds need docker. |
| `resolver/blocky.yml` | Low-medium. | `blocky validate` at `agentctl up`. | Not tested offline (could pin and fetch blocky like agentgateway). |
| `profiles/*.yaml` | Medium. | Indirectly at spawn. | Each must load, except the listed known-failing `sealed` (`mcp_tools`). |
| `lib/agentctl/bundle.sh`, `bin/agent-fetch` (ADR 0020) | High. Agent-written git data reaches the operator's clone. | By hand. | `bundle-in`/`bundle-out` under stubs (names, terminal refused, bundle only on stdin); their fixed scripts run with real git on a scratch `/workspace`; `agent-fetch` on scratch repos: verify, ref filter, fsck, size cap, quarantine refs, control characters. |
| `lib/agentctl/killswitch.sh`, `gateway/deny-all.yaml` (ADR 0023) | High. The emergency stop. | By hand; deny-all with the pinned binary. | Under stubs: the kill file, every agent container and unit stopped, refusals while killed (also mid-spawn/recreate), banner, reload, resume, failure reports. deny-all validated. |
| `orchestration/bin/tasks-setup`, `orchestration/bin/tasks` (ADR 0025) | Low-medium (operator-only, downloads bd). | By hand. | `--check` offline (curl stubbed: changes and downloads nothing), a mismatched bd refused. The real setup isn't run. |
| `images/pi/agw-validate` (ADR 0021) | Low. | By hand. | Run with the pinned binary on a good and a bad config. |
| `tests/smoke.sh` | — | Not written. | Written (ADR 0031), run by the operator as root on the host; not yet run. |

## Decision
- **One entry point, `tests/run.sh`**, from the repo root or anywhere. It exits non-zero on any failure:
  1. **shellcheck -x** on every shell script, found each run (`git ls-files`, tracked and untracked: `*.sh`
     and sh/bash shebangs). `lib/agentctl/*.sh` are checked one by one with SC2034 off: they share
     variables across files, and `shellcheck -x bin/agentctl` doesn't report problems inside sourced
     files (checked). It also checks that `bin/agentctl` sources every library file.
  2. **The pinned agentgateway binary:** `$AGENTGATEWAY_BIN`, or `agentgateway` on PATH, or the cache
     `tmp/test-cache/` (gitignored, never installed), or a download from the release in `versions.env`.
     Every candidate must match `AGENTGATEWAY_SHA256`. Offline, or with `--offline`, the validation
     tests are skipped, with a message saying so.
  3. **The unittest suites** (`tests/test_*.py`), run in parallel by `tests/runner.py` (stdlib only),
     one line per test class.
- **agentctl runs from a copy of the tree** in a temporary directory. The test changes the four path
  constants at the top of `bin/agentctl` with a regex, and fails if any of them can't be found. No
  production change: the constants stay hard-coded, because agentctl runs through sudo, and must not be
  pointable at other code. `tests/stubs/` put `docker`, `systemctl`, `sudo`, `id` and `sleep` first on a
  PATH that has only `/usr/bin:/bin` after them. The stubs log each call's argv, and the values of the
  secret-bearing variables that agentctl passes by name. They keep just enough state for agentctl's
  logic: which containers exist and run, which units are enabled, and the config the gateway would see.
  An unknown docker verb exits 99, so a new docker use shows up in the tests.
- **Checked after every agentctl test, over every recorded call:**
  - No secret value appears in any argv: the Claude token, gateway tokens (all seen during the test),
    the provider key, the Telegram token, the session key.
  - Every `docker create`/`run` has `--runtime=runsc --read-only --cap-drop ALL --security-opt
    no-new-privileges` and `--user`; every `create` also has `--memory` and `--pids-limit`, and a
    non-root user. Every `run` is `--rm --network none`.
  - No `docker.sock`, no `--privileged`, no host or container network, and no `--cap-add` except
    `CHOWN` (agent_chown).
  - Every `sudo` call is `-n` and is allowed by `host/sudoers.d/agentplane`.
- **A known bug is an `expectedFailure` test**, with a comment. When the bug is fixed, the test passes
  unexpectedly, which fails the suite, so the marker gets removed.
- **Speed:** about 25 s on the dev host (8 cores, 117 tests), without the one-time download.
  Amended 2026-12-14 (184 tests, 82 s on the dev host, minutes in an agent's gVisor sandbox): process
  starts are what's slow under gVisor, so the stubs' call log uses only bash builtins (a call claims its
  number by creating its record with noclobber, O_EXCL, instead of under flock); the runner starts the
  slowest tests first (times from the last run in `tmp/test-cache/durations.json`) and takes `-j N`;
  shellcheck runs alongside the unit tests. Where TMPDIR is noexec (an agent's `/tmp`), only the copies
  of scripts that are run go to `tmp/scratch/`; agentctl's state, the stub logs and the tracker's
  database stay in the old TMPDIR (`AP_TEST_DATA_TMPDIR`, `data_mkdtemp()` in `tests/support.py`). Never
  put anything that is run, or whose not running a test asserts, in a data directory.
  Amended 2026-12-18 (196 tests: ~75 s, of which the 35 tracker tests are ~55 s, almost all bd's own
  start-up cost, ADR 0025): `tests/run.sh` runs the tracker tests only when something they cover
  (`orchestration/`, `tests/support.py`, `tests/runner.py`, `tests/stubs/`, `versions.env`) differs from
  `main`, committed or not; with `--all`, a PATTERN, or `BD_TEST_BIN` set; or when there's no `main` to
  compare with. Otherwise about 25 s. `orchestration/` is frozen until ADR 0032 retires it, so they
  rarely need to run. Run `tests/run.sh --all` before merging to `main`.
  Amended 2026-12-19 (ADR 0032, the required check): `--strict` makes a skipped test a failure. CI
  (`.github/workflows/checks.yml`) runs `tests/run.sh --all --strict` on GitHub's `ubuntu-24.04` runner,
  as its non-root user, so a failed download of the pinned binaries, a missing tool or a run as root
  fails the check rather than passing it with tests skipped.
  Amended 2026-12-20 (where CI's time goes; PR #2's run, 1m34s, 347 tests): job setup, checkout and
  `apt-get` ~9 s; the pinned downloads ~8 s (no cache on CI; ~4 s of it `npm ci` for pi); the unit tests
  ~75 s wall, with shellcheck alongside. The runner's per-class times are sums of their tests' and add up
  to ~300 s across the runner's CPUs: the tracker tests (`test_orchestrate.Orchestrate`, bd start-up)
  150 s, half of it; agentctl under stubs ~100 s over many classes (`AsAgent` 19 s, `Ownership` 10 s);
  everything else under 10 s a class (`test_pi_subagents` ~9 s). Retiring `orchestration/` (ADR 0032)
  takes roughly 35-40 s off the wall time; caching `tmp/test-cache` in the workflow, the ~8 s of
  downloads. Re-measure from the per-class lines in the job's log.

## Consequences
- Run `tests/run.sh` before committing (CLAUDE.md). A dev agent can run it in the sandbox (step 2 of the
  plan); with no network there, the dev image should carry the pinned agentgateway (`$AGENTGATEWAY_BIN`
  or on PATH), or those tests are skipped.
- New code paths need their stub behaviour. A new docker verb fails with exit 99 until the stub knows it.
- Still untested offline: real docker and gVisor behaviour, the image builds, `install.sh`, the firewall
  as applied (`tests/test_firewall.py` checks the rules `--dry-run` prints and the site.env it refuses),
  the units, `blocky validate`, the gateway's runtime behaviour, and agent_wipe (the test's agent
  directories belong to the test user, so destroy takes the direct `rm` path). These are for
  `tests/smoke.sh` on the host.
- Findings from writing the tests (not fixed here, except the first):
  - `lib/agentctl/bundle.sh` failed shellcheck (SC2016 on its `sh -c` scripts), unseen because
    `shellcheck -x bin/agentctl` skips sourced files. Marked with a disable directive.
  - `bin/claude-token` stores a truncated token without a word if `claude setup-token`'s output wraps
    the token across lines: the first fragment matches the pattern. Whether real output wraps is
    unverified (TODO: record `claude setup-token` in an 80-column terminal).
    `test_wrapped_token_is_not_truncated` is an expected failure until then.
  - `render.py` checks `claude_code.enabled` for truthiness, so `enabled: "false"` (a quoted string)
    turns Claude on for a pi profile. A non-mapping `budget`, `models` or `claude_code` crashes with a
    traceback instead of a `render:` message (it still exits 1, so fails closed).
  - Helper containers (`agent_chown`, `agent_wipe`, the config checks, and the gateway and resolver
    validation runs) have the base hardening and `--network none`. They have no `--memory` or
    `--pids-limit`, except the config checks, which use the agent's limits. They're short-lived, but
    the invariant in CLAUDE.md only covers agent containers. **Fixed** (ADR 0031): they get
    `HELPER_LIMITS`, and the invariant checks now require `--memory` and `--pids-limit` on every `run`.
  - A gateway config that fails validation in `reload` leaves `config.yaml.new` behind (the next
    render overwrites it).
