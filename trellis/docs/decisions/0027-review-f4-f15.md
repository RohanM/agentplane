# 0027: Review findings F4–F15: install checks, pins, safe gateway changes

Date: 2026-12-14 · Status: accepted. Fixes or triages findings F4–F15 and the doc/code inconsistencies of
`docs/reviews/2026-12-13-pi-reviewer.md` (written at `ab9833f`; ADRs 0016–0025 changed much since).
**Amends 0010 and 0008** (where the Telegram token lives), **0023** (a lock that kill-all doesn't take)
**and 0019** (recreate's compare-and-apply holds the lock).

## Context
The review's second wave is about operations rather than isolation: a fresh host that can't run
`agentctl` (F4), floating pins (F5), gateway changes that can leave the plane worse off when a step fails
(F6, F7, F15), concurrent `agentctl` runs (F8), and a renderer that one broken agent directory stops
(F12). The rest are smaller, or need the operator.

## Decision
| # | Finding | Now |
|---|---|---|
| F4 | python3-yaml not installed or checked | **Fixed.** `install.sh` checks every host command it, agentctl and the firewall use, installs `python3-yaml` (Ubuntu's archive), and in both modes renders every profile (one an existing agent uses must render) and runs `web-firewall.sh --dry-run` on the site.env it is about to install (`--dry-run` takes a path now). |
| F5 | gVisor and the base image float | **Fixed.** `versions.env`: `GVISOR_APT_DIST=20261207`, `GVISOR_VERSION=20261207.4`, `GVISOR_KEY_FINGERPRINT`, and `BASE_IMAGE=debian:bookworm-slim@sha256:e67eeead…` (all read 2026-12-14). `install.sh` installs exactly that runsc, holds it, writes the dated suite, refuses a key with another fingerprint, and dies on an unpinned `versions.env`. The gateway, resolver and ZeroClaw image tags now hash their build args, so a new digest builds new images (before, a `BASE_IMAGE` change reused the old tag). The Debian packages the images `apt-get install` are **not pinned** (no snapshot.debian.org) until the Phase 6 update process (operator, 2026-12-14, quiz A9). |
| F6 | `up gateway` removes the gateway first | **Fixed.** The new container is created as `ap-gateway-next` while the old one runs; then the old unit is stopped (disable, the only stop sudoers allows), the old container removed, the new one renamed and enabled. A failure after the stop runs a trap that starts whichever gateway container exists. (The agent-restart loop the review also cites went with ADR 0016.) |
| F7 | destroy deletes the token before revoking | **Fixed.** The token goes to `token.revoking`, the config is applied, and the file is deleted only after the gateway logged the reload. On failure it goes back and destroy says the key may be live (rerun, or kill-all). |
| F8 | no lock on the gateway config | **Fixed.** `gw_lock`: `flock` on `$AP_HOME/gateway.lock` (not `$GW_DIR`, which the gateway mounts), held until agentctl exits, re-entrant. Taken by spawn, recreate, destroy, reload, up gateway, resume, and `apply_gateway_config` itself. Others wait (with a message) up to 5 minutes. **kill-all never takes it** (ADR 0023: never wait). Instead, after installing a config, `apply_gateway_config` re-checks the kill switch and puts deny-all back if kill-all ran meanwhile. Amended 2026-12-18 (maintenance plan item 9): spawn, recreate and destroy also take a per-agent `flock` on `$AP_HOME/agents/.<name>.lock` before reading the agent's files, and refuse at once if it's held; always before `gw_lock`, never while holding it. Two spawns of one name could otherwise leave the first agent registered with the second's key. |
| F9 | writable state over the config directory | **Needs verification; nothing built.** Whether ZeroClaw v0.9.0 or pi 1.10.0 reads any other agent-writable file in that directory at startup is unknown. Check on the host: `strace -f -e trace=openat` (or the binaries natively, with a scratch dir) on a fresh start of each, then list the files they open in the state directory. If one can change providers, MCP or policy, move state out of the config root (the review's fix). The operator chose the check first (2026-12-14, quiz A10). |
| F10 | Telegram token in the container's config | **Docs corrected; the fix needs the operator.** `docker create -e NAME` keeps it out of `ps`, but Docker stores it in the container's config (`docker inspect`, docker group only: agentplane, which can read the secret file anyway). ADR 0008, 0010, the template and `gw_docker` now say so. **Accepted as is** (operator, 2026-12-14, quiz A5): the token stays in the gateway's environment; no file-based path rewrite. |
| F11 | the ipv6 sysctl isn't applied | **Fixed (the claim).** web-firewall.sh no longer says agents set it. IPv6 is kept out by networks without IPv6 and the ip6tables drops. Adding the sysctl is a `TODO`: runsc support is unverified (the check is in the script's header). |
| F12 | render.py dies on one bad agent directory | **Fixed.** A directory with a token but a bad name, a missing or unreadable profile or token, a profile that no longer exists, or a malformed token is skipped with `render: skipping` (was `render: warning:` until 2026-12-19), its key left off (fail closed for that agent). A profile that exists but doesn't validate still stops the render (a repo error; install.sh now checks). `resume` stays strict: it refuses while the render skips an agent (other warnings, which leave every agent in, it passes on). |
| F13 | catalog can't price cache writes | **Fixed.** `cacheWrite` is an optional rate (a rate field of v1.8.1, from the binary); others are still refused. Checked: the pinned gateway validates and loads such a catalog. Whether Claude usage counts against the USD budget is still ADR 0015's open question. |
| F14 | agent output reaches the operator's terminal | **Needs the operator; not built** (`lib/agentctl/workspace.sh` belongs to another branch). Proposed: `run`, when stdout is a terminal, filters out ESC and other C0/C1 controls but newline and tab (raw when redirected, and `--json` unchanged). `attach` can't be filtered (tmux in the container is agent-controlled): document it and use a terminal that ignores OSC 52 clipboard writes and title changes. **Accepted risk** (operator, 2026-12-14, quiz A6): `run`'s output stays unfiltered; nothing built. |
| F15 | spawn's half-state | **Not a bug; message improved.** `destroy` revokes the key whatever the gateway did (and since F7 deletes the token only after that). spawn's failure message now says when the key may be registered. |

Also fixed, outside the review's list: `claude_code.enabled` must be a YAML boolean (the string `"false"`
enabled Claude), and `budget`, `models`, `claude_code` must be mappings and `allowed_tools` a list (they
crashed with a traceback, or a string passed as a tool list).

**Doc/code inconsistencies:** fixed: architecture §5 Phase 3 container flags (no `--dns`, no restart
policy) and §4's `file_download` row; ADR 0008/0010 on the Telegram token; README's `restore` step and
agentctl's usage (stats, backup, restore aren't built); the dead `AGENTS=` in `site.example/site.env`; the
IPv6 claim (F11). Already fixed before this: the firewall README's status, the MCP allow-all (ADR 0024),
"respawn assistant" (now `recreate`, ADR 0019), and kill-all (ADR 0023).

## Consequences
- **Deploying:** `install.sh` moves runsc from 20261207.1 (on the host) to 20261207.4 and holds it; running
  containers keep their runsc until restarted. The new image tags mean `agentctl up` rebuilds the gateway
  and resolver images, and `agentctl recreate assistant` the ZeroClaw image.
- A later gVisor point release replaces 20261207.4 in its suite: a fresh install then fails at
  `apt-get install runsc=…` until `versions.env` is bumped. That is the intended failure.
- The images' `apt-get install` steps still use Debian's live bookworm archive (not a snapshot), by the
  operator's choice (F5 above), until Phase 6.
- `agentctl` commands that change the gateway config now run one at a time. A hung one holds the lock;
  kill-all still works, and the others say what they wait for.
- An agent whose directory breaks loses gateway access (its key is left out) until fixed or destroyed;
  the warning names the fix.
- **TODO on the host:**
  - `sudo ./install.sh --check`, then `sudo ./install.sh`: runsc 20261207.4 held (`apt-mark showhold`),
    `/etc/apt/sources.list.d/gvisor.list` names the `20261207` suite; a second run changes nothing.
  - `agentctl up gateway` with the gateway running ends with "gateway up", and agents stay up. This also
    checks that Docker accepts a second container with the gateway's fixed IPs at create time.
  - `agentctl destroy` of a scratch agent says "revoked"; a call with its old token then gets 401.
  - F9's strace check; F11's runsc sysctl check; F10's question below.

## Questions for the operator
Answered 2026-12-14 (operator quiz A5, A6, A9, A10; the quiz is in git history:
`git show e0da3a3:docs/plans/next-session.md`): 1, leave the token in
the environment; 2, leave `run` unfiltered (accepted risk; no terminal advice written yet); 3, run the
strace check first; 4, the base digest is enough until Phase 6. The questions as asked:

1. **F10:** keep the Telegram token in the gateway's environment (and so in `docker inspect`), or try
   to read it from a file? A path rewrite takes `$ENV`; whether it can take a file is untested (try with
   the pinned binary first).
2. **F14:** filter `agentctl run`'s output on a terminal (as above), and which terminal settings to
   recommend for `attach`?
3. **F9:** run the strace check, or restructure the state mounts anyway?
4. **F5:** pin the images' Debian packages too (snapshot.debian.org), or is the base digest enough?
