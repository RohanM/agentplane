# Working on trellis from inside a trellis sandbox

For agents (pi, or Claude through pi-claude-bridge) that develop this repo from a pi container (ADR 0021).
`CLAUDE.md` still applies in full: its invariants and conventions are the rules. This file only adds what
is different inside the sandbox. The repo's layout is in `README.md` ("Layout").

## Where you are
- A gVisor container, as uid 10001, with a read-only root filesystem. Writable: your workspace
  (`/workspace`, kept), `/tmp` and `$HOME` (both tmpfs, lost when the container restarts).
- **No docker, no sudo, no systemd, no gVisor.** You can't build images, run `install.sh` or
  `trellis`, start the gateway, or test the firewall. Don't try to install them.
- No secrets. A Claude-enabled agent's `CLAUDE_CODE_OAUTH_TOKEN` is a placeholder; the gateway adds the
  real token (ADR 0034).
- Network: `web` (internet, but no LAN or host) or `sealed` (the gateway only: no `git clone`, `pip`
  or `curl` to the internet). Your profile decides.

## Running the checks
From the repo root:

```sh
tests/run.sh                 # everything below, and the tests in tests/ (ADR 0022)
```

`/tmp` is mounted `noexec` here, so `tests/run.sh` keeps the temporary files that get run in
`tmp/scratch/` (gitignored) and says so; the rest (trellis's state and the stubs' logs) stays in
`/tmp`, which is much faster here. To run one test file directly, set
`TMPDIR=$PWD/tmp/scratch TR_TEST_DATA_TMPDIR=/tmp` yourself. A full run is slow here (minutes): while you
work, run only the tests you touch (`tests/run.sh trellis.Spawn`), then the whole suite once at the end.

Single checks, while you work:

```sh
shellcheck -x bin/trellis install.sh uninstall.sh bin/claude-token host/firewall/*.sh \
  images/pi/{trellis-pi,pi-loop,pi-session,agw-validate}
python3 bin/render.py profile profiles/pi-web.yaml           # any render.py command (needs PyYAML: installed)
mkdir -p /tmp/agents && printf %064d 0 >/tmp/agents/notify_key && python3 bin/render.py gateway gateway/config.template.yaml /tmp/agents profiles /tmp/agents/notify_key 123456789 yes 172.30.30.0/24 trellis=owner/trellis >/tmp/gw.yaml
agw-validate /tmp/gw.yaml    # the pinned agentgateway's --validate-only, with dummy secrets
```

- `shellcheck -x bin/trellis` also checks `lib/trellis/*.sh`, which it sources. The image's shellcheck
  is Debian bookworm's (0.9.0), the same as the host's.
- `agw-validate` (`images/pi/agw-validate`) checks a rendered config, never the template: render it first.
  To render agent keys too, make `/tmp/agents/<name>/token` (64 hex characters) and `.../profile` (a
  profile name).
- `python3 -I -S bin/render.py` is how trellis runs it (with `-S`, `render.py` adds the dist-packages path
  when PyYAML is needed).

Anything you couldn't check here (an image build, `trellis` against real Docker, `install.sh`, the
firewall) goes in your hand-back, marked `TODO` with how the operator can verify it.

## Handing work back
Commit on a branch named for your task. Never push: you have no credentials, and the operator fetches
your commits as a git bundle. If git asks who you are, set it in the repo only
(`git config user.name "<agent name>"`, `git config user.email "<agent name>@trellis.invalid"`).
Follow `CLAUDE.md` for commit messages and ADRs. End with a short report: what changed, what you ran,
and what is unverified.
