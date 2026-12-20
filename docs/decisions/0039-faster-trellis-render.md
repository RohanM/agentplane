# 0039: Faster render and trellis startup

## Context

Process startup, not shell logic, dominated trellis commands. A 2026-12-20 profile of `tests/runner.py`
(307 tests, 40.0s wall, 289s CPU) found 490 `bin/render.py` starts across 474 trellis invocations. Each
started Python, imported PyYAML, and loaded the profile, taking ~60-80ms; `spawn` paid it four times.
The test suite also paid 6 `openssl` calls per test environment for a certificate its mocked gateway
never served.

## Decision

- `render.py` runs with `python3 -I -S`; the dist-packages path is added only when PyYAML is actually
  needed. Heavy imports are lazy. Profile YAML takes a small fast parser for the subset profiles use,
  falling back to PyYAML for anything else so error and typing semantics stay PyYAML's.
- A trellis invocation starts one persistent `render.py --server` for renders that don't read stdin,
  framed with NUL delimiters; `render_stop` kills it on exit. Subshells call the one-shot renderer
  directly because Bash closes coproc file descriptors in them.
- `INFRA_USER` is looked up only when an infrastructure container starts. Image tags are cached in
  `$TR_HOME` behind a metadata fingerprint (path, size, mtime, ctime and build args); a mismatch
  recomputes the full content hash.
- The test harness shares one generated TLS fixture per worker, uses libyaml's loader, and drops the
  `env` shebang hop in its stubs. `tests/bench.py` times the hot commands under the stubs.

## Consequences

- `spawn` drops from 455ms to ~250ms, `recreate` from 405ms to ~170ms, and the suite from 40s to
  ~28s wall (289s to 166s CPU) on 8 cores. No behaviour, CLI or on-host dependency changes; PyYAML is
  still required.
- A cached image tag trusts file metadata; any content edit changes ctime, and a missing or stale cache
  only costs one full hash. The render server adds one forked Python process per rendering command and
  one wire protocol (only the first render of a command pays startup).
