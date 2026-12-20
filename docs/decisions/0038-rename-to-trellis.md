# 0038: Rename agentplane to trellis, and agentctl to trellis

Date: 2026-12-20 · Status: accepted; the repo is renamed, the host cutover is pending. Supersedes the *names* in every earlier
ADR, not their decisions. No invariant in `CLAUDE.md` changes.

## Context
The idea of a single-host "agent plane" is Nate Berkopec's (@nateberkopec). This project began as an
implementation of it and kept the name. The operator wants to stop sharing a name with him, to credit him
properly in the README, and to build a web UI ("the software garden") in a separate repo on top of this
one. The garden metaphor gave **trellis**: the structure agents grow along, which is what the sandbox and
gateway are.

The operator chose a **hard cutover**: everything changes, `agentctl` becomes `trellis` (no `ctl`), and no
old name keeps working. Host state need not survive: the host is uninstalled under the old names and
installed fresh under the new ones.

Measured 2026-12-20 on `main` at `f53125e`, after ADR 0037 removed `orchestration/` and the `bd` tracker
(781 tracked files, this ADR not yet among them):
- `agentplane` 964 times, `AGENTPLANE` 49, `agent-plane` 11, `agent plane` 3, `AgentPlane` 1.
- `agentctl` 985 times. 18 tracked paths carry it: `bin/agentctl`, the 12 files of `lib/agentctl/`,
  `tests/test_agentctl.py`, and 4 ADRs (0002, 0014, 0019, 0029).
- 13 tracked paths carry `agentplane`: 8 systemd units, `host/sudoers.d/agentplane`,
  `images/pi/agentplane-pi`, and 3 ADRs (0002, 0028, 0032).
- The short prefix `ap`: Docker names and networks (`ap-web`, `ap-sealed`, `ap-gateway`, `ap-dns`, …),
  iptables chains (`AP-WEB-EGRESS`, …), and shell variables and site keys (`AP_OPT`,
  `AP_WEB_GATEWAY_IP`, …).
- `ap-` and `AP_` also occur inside other words: `--cap-drop`, `--cap-add`, `CAP_NET_RAW`, `map-example`.
  A bare substring rule would rewrite `--cap-drop ALL`, one of the `CLAUDE.md` invariants.
- `uninstall.sh` already removes the containers, units, networks, firewall chains, sudoers file, command
  and `/opt` tree, and with `--purge` the state, logs, secrets and both users. It leaves the Docker images
  (`agentplane/<image>:<tag>`) behind.

`trellis`, `tr-`, `TR_` and `TR-` appear nowhere in the repo, so there are no collisions inside it.

## Decision

### Name map
Applied in order, longest and most specific first. "Word start" means not preceded by a letter, digit or
`_` (a `(?<![A-Za-z0-9_])` lookbehind), so `ap-web` matches and `cap-drop` does not.

| Old | New |
|---|---|
| `agentctl`, `AGENTCTL`, `Agentctl` | `trellis`, `TRELLIS`, `Trellis` |
| `agentplane`, `AGENTPLANE`, `AgentPlane` (paths, users, units, image, env vars, headers, labels, placeholder token, `@agentplane.invalid`, repo names) | `trellis`, `TRELLIS`, `Trellis` |
| `ap-`, `AP-`, `AP_` at word start | `tr-`, `TR-`, `TR_` |

The name stays lowercase in prose, as `agentplane` was. The four prose uses of "agent plane" are edited by
hand: links to `speedshop/agent-plane` and the "infinite agent plane" in `docs/architecture.md` name
Nate's idea and stay.

The `trellis` command and the `trellis` user share a name. That is fine: the command is
`/usr/local/sbin/trellis`, the operator runs `sudo -u trellis trellis …`.

### Historical text is not rewritten
ADRs 0001–0037 and `docs/plans/` keep their text and filenames, so history stays true and links keep
working. The rewrite excludes `docs/decisions/0*` (those ADRs, and this one, which names the old names on
purpose) and `docs/plans/`. `CLAUDE.md` gets one line: "Before 2026-12-20 this project was called
agentplane and its command agentctl; ADRs before 0038 use those names." Everything else is rewritten.

### Credit
README credits Nate Berkopec's *agent plane* near the top, linking his blog post
(`speedshop.co/blog/cybersecurity-and-ai/`) and `github.com/speedshop/agent-plane` (which `SECURITY.md`
already credits), and says the project was called agentplane until 2026-12-20.

### Compatibility
None. No alias, no fallback, no dual-label matching, and no migration script. `uninstall.sh` and
`install.sh` are the migration, and both stay useful after it.

### Repo change
One branch (`rename-to-trellis`) off `main`, three commits:
1. `uninstall.sh --purge` also removes the images: `docker images -q --filter 'reference=agentplane/*' | xargs -r docker rmi -f`.
   This is the only change made under the old name, so the old tree's uninstaller leaves nothing behind.
2. `git mv` of the renamed paths (8 units, the sudoers file, `agentplane-pi`, `bin/agentctl`,
   `lib/agentctl/`, `tests/test_agentctl.py`). No content changes, so git pairs each rename exactly. Tests
   fail here and pass after the next commit.
3. Content rewrite by a throwaway script applying the name map to tracked text files, outside the
   historical paths; plus README credit, the `CLAUDE.md` line, and this ADR to `accepted`.

### Host cutover (operator)
1. Fetch any agent work worth keeping (`bin/agent-fetch`). Workspaces do not survive.
2. Optionally copy `/etc/agentplane/secrets/` aside; otherwise re-provision them in step 5 from
   `site.example/secrets.README` (`bin/claude-token` for the Claude token).
3. From the old tree (commit 1, before the rename): `sudo ./uninstall.sh --purge --yes`.
4. Rename the GitHub repo to `trellis` first: `pi-lead`'s git grant now names the alias `trellis`, and the
   gateway's allowlist matches owner/repo exactly, so GitHub's redirect from the old name does not help.
   In `site/site.env` (git-ignored, so the rewrite misses it), rename the `AP_*` keys to `TR_*`, and set
   `GITHUB_REPOS="trellis=RohanM/trellis"`.
   `rm -rf ~/.local/share/agentplane`: the retired tracker's data and run logs (ADR 0037 left them).
5. From the new tree: `sudo ./install.sh`, put the secrets in `/etc/trellis/secrets/` with group `trellis`,
   `sudo -u trellis trellis up gateway`, `up resolver`, then spawn agents again.

### Verification
Before merging to `main`:
- `git grep -Iil 'agentplane\|agentctl\|agent-plane\|agent plane'` returns only the historical paths,
  this ADR, the README credit line and the `CLAUDE.md` line.
- `git grep -InP '(?<![A-Za-z0-9_])(ap-|AP-|AP_)'` outside the historical paths returns nothing.
- `git grep -c -- '--cap-drop ALL'` gives the same count before and after the rewrite (6 today).
- The distinct-token listing (`git grep -Iohi '[A-Za-z0-9_./-]*trellis[A-Za-z0-9_./-]*' | sort | uniq -c`)
  and `git grep -niP 'trellis\W{1,3}trellis'` are read once. The second catches prose that named project
  and command together ("agentplane's agentctl" is now "trellis's trellis"); `sudo -u trellis trellis`
  is intended.
- `tests/run.sh` passes.

After the cutover, on the host:
- `sudo ./install.sh --check` lists only the steps it always runs (the repo copy, chmods, the firewall,
  `daemon-reload`, enabling the firewall and broker units), the same list as before the rename.
- No process runs as an old user: `ps -eo user,cmd | grep agentplane`. (The cutover found the old broker
  still running: `uninstall.sh` stopped units with `systemctl disable --now 'agentplane-*'`, which takes no
  pattern, and hid the error. Fixed in `uninstall.sh` on this branch.)
- `sudo -u trellis trellis status`, `ps`, `diag` are healthy; `sudo tests/smoke.sh scratch-agent` passes.
- An agent run reaches the model through the gateway, and the Claude route adds the operator token
  (ADR 0034): this checks the `x-trellis-agent` header and the gateway config renamed together.
- `trellis kill-all` stops a running scratch agent found by the `trellis.role` label.
- Nothing named `agentplane` or `ap-*` is left: `docker ps -a`, `docker network ls`, `docker images`,
  `systemctl list-units 'agentplane*'`, `iptables -S | grep AP-`, `getent passwd agentplane
  agentplane-broker`, `ls -d /opt/agentplane /etc/agentplane /var/lib/agentplane* /var/log/agentplane`.

### Outside the repo (operator)
- `git remote set-url origin` after the GitHub rename (cutover step 4).
- In `~/.ssh/config`, rename `Host github-agentplane` to `github-trellis` and `~/.ssh/agentplane_deploy`
  to `~/.ssh/trellis_deploy`. The deploy key stays attached through a repo rename.
- Rename the private `agentplane-site` repo to `trellis-site`.
- If the GitHub App's name has `agentplane` in it, rename it. Its id and key do not change, so nothing on
  the host needs to.
- `mv /home/rohan/agentplane /home/rohan/trellis`, move `~/.claude/projects/-home-rohan-agentplane/` to
  `-home-rohan-trellis/`, and update the memory files that name the old paths and commands.
- Rebase or merge `main` into any open branch *after* the rename lands, because path renames conflict.

## Consequences
- One flag day with no agents between uninstall and reinstall. Workspaces and agent keys are discarded;
  the operator fetches any work worth keeping first.
- The cutover exercises `uninstall.sh --purge` and a from-scratch `install.sh` on the real host, which
  nothing has done since the first install.
- Anything holding an old name breaks loudly: a missed header or label shows up as a failing check, not a
  silent mix of two names.
- ADR history keeps the old names, so old ADRs need the `CLAUDE.md` line to be readable.
- TODO, before committing to the name: "Trellis" is also roots/trellis, a WordPress server stack with a
  `trellis` CLI. It does not conflict on this host, but it will clash in searches. Check GitHub, domain and
  package names; if the name is unusable, only the map's right-hand column changes.
