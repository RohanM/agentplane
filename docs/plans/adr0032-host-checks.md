# ADR 0032 on the host: install and checks, in order

Date: 2026-12-19 · Steps 0–5 of ADR 0032 are built and pass `tests/run.sh --all --strict` off the host.
None of it has run on the host yet. These checks come from the lanes' reports, merged into one order.
Each section depends on the ones before it. Stop at the first failure.

## 1. Before installing
- From the repo, on main: `tests/run.sh --all --strict`.
- Add to `site/site.env`:
  - `MAX_AGENTS=6`
  - `GITHUB_REPOS="agentplane=RohanM/agentplane"`
  - `GITHUB_APP_ID` and `GITHUB_INSTALLATION_ID` come in section 6. Until then the token timer stays off.

## 2. Install and the gateway (steps 0, 3, 4)
- `sudo ./install.sh --check`, then `sudo ./install.sh`, then `sudo ./install.sh --check` again. The second
  check should show the broker as `ok: running`.
- `sudo /opt/agentplane/host/firewall/web-firewall.sh --check`
- `sudo -u agentplane agentctl up gateway`. **Do this before any spawn, destroy, reload or recreate**:
  until the gateway is restarted with the Claude token mounted, agentctl refuses gateway-config changes
  and says so. It also builds the gateway image (new entrypoint) and makes the TLS CA for :4200.
- The Claude token is mounted and readable under runsc:
  - `sudo docker inspect -f '{{range .Mounts}}{{println .Source .Destination}}{{end}}' ap-gateway` lists
    `/etc/agentplane/secrets/claude/operator.oauth_token /run/secrets/claude_oauth_token`
  - `sudo docker exec ap-gateway test -r /run/secrets/claude_oauth_token && echo readable`

## 3. Existing agents (step 0)
- `sudo -u agentplane agentctl status`, then `sudo -u agentplane agentctl recreate <agent>` for each pi
  agent. The first one rebuilds the pi image (gh, the placeholder token).
- `sudo tests/smoke.sh hardening secrets gateway-auth`
- `sudo tests/smoke.sh claude-live` (one real call on the subscription). If the gateway log shows 403 with
  reason "Authorization", the bridge's user agent doesn't match the `claude-cli/` rule: delete the two
  `authorization:` lines from the template's `claude-*` entry, reinstall, `agentctl reload`. Note any
  Claude Code feature that fails with the placeholder (ADR 0034 asks for that list).
- Rotate the Claude token, since every Claude agent has held it: `bin/claude-token`, then
  `sudo -u agentplane agentctl up gateway`, then `sudo tests/smoke.sh claude-live` again.

## 4. The broker (step 3)
- `systemctl status agentplane-broker`; `journalctl -u agentplane-broker -n 5` shows
  `{"event": "listening", "addr": "172.30.30.1:3100"}`.
- `id agentplane-broker`: no docker or agentplane group.
- `sudo iptables -S AP-BROKER-INPUT`; `sudo iptables -C INPUT -p tcp --dport 3100 -j AP-BROKER-INPUT`
- From the host, `curl -sS --max-time 3 http://172.30.30.1:3100/mcp` times out, and
  `sudo journalctl -k -g 'ap-drop broker' -n 3` shows the drop.
- `sudo -l -U agentplane-broker`. Then, with an existing agent `<a>`:
  - `sudo -u agentplane-broker sudo -n -u agentplane /usr/local/sbin/agentctl --as <a> status --json` prints JSON
  - `sudo -u agentplane-broker sudo -n -u agentplane /usr/local/sbin/agentctl --as <a> recreate <a>` is refused by sudo

## 5. Grants, owners and the MCP tools (steps 2, 3, 5)
- `sudo -u agentplane agentctl spawn pi-lead lead`
- `sudo docker exec pi-lead pi mcp list` reports `agentplane: connected, 8 tools`. This also proves the
  gateway reaches the broker from the `--internal` ap-mcp network under runsc.
- `sudo -u agentplane agentctl --as lead spawn pi-dev impl` prints only `lead-impl`;
  `sudo -u agentplane agentctl status --json | jq '.agents[] | {name, owner}'` shows it owned by `lead`.
- `echo 'reply with ok' | sudo -u agentplane agentctl --as lead run lead-impl` runs.
- `sudo -u agentplane agentctl --as lead spawn pi-web x; echo $?` prints `3`.
- `sudo -u agentplane agentctl --as lead status --json | jq '[.agents[].name]'` lists only `lead` and `lead-impl`.
- `echo test | sudo -u agentplane agentctl --as lead notify` arrives on Telegram as `lead: test`.
- `sudo -u agentplane agentctl destroy lead-impl` (keep `lead` for section 6).
- `journalctl -u agentplane-broker -n 10` shows the calls from `pi mcp list` with `"caller": "lead"`.
- Later, with lead's children gone: `sudo -u agentplane agentctl destroy lead` prints
  `destroying lead and what it owns, children first: …`.

## 6. GitHub (step 4)
- Create the GitHub App: Contents read-write, Pull requests read-write, Metadata read, **no Workflows**, no
  webhook. Install it on `RohanM/agentplane` only. Generate a private key, then:
  - `sudo install -d -m 0750 -o root -g agentplane /etc/agentplane/secrets/github`
  - `sudo install -m 0640 -o root -g agentplane <downloaded>.pem /etc/agentplane/secrets/github/app.pem`
  - set `GITHUB_APP_ID` and `GITHUB_INSTALLATION_ID` in `site/site.env`, then `sudo ./install.sh` (enables
    the token timer).
- Rulesets on `RohanM/agentplane`:
  - `main` (target: the default branch): enforcement Active, no bypass; rules: restrict deletions, block
    force pushes, require a pull request (0 approvals), require the status check `tests` from GitHub
    Actions.
  - "non-agent branches": all branches except `agents/**` and `main`; bypass: the Repository admin role
    (the operator), always; rules: restrict creations, updates and deletions, block force pushes. `main` is
    excluded because "restrict updates" also blocks merges: the `main` ruleset protects it instead.
  - "tags": all tags; bypass: Repository admin, always; rules: restrict creations, updates and deletions,
    block force pushes.
  - Check with `gh api repos/RohanM/agentplane/rules/branches/main` (and `.../rules/branches/agents/x`,
    which should be empty) that GitHub enforces them. An inactive `main` ruleset lets the App merge before
    `tests` finishes.
- `sudo -u agentplane agentctl up gateway` (mints a token), then `sudo -u agentplane agentctl github-token`
  and `sudo -u agentplane agentctl logs gateway | grep 'resource changed, reloading'` (the token file
  reloads under runsc).
- `systemctl list-timers agentplane-github-token.timer`;
  `sudo systemctl start agentplane-github-token.service; journalctl -u agentplane-github-token -n 20`
- `sudo -u agentplane agentctl recreate lead` (the CA mount and git environment).
- `sudo tests/smoke.sh github` (read-only: ls-remote, a dry-run push, `gh api`, GraphQL 403, an unmapped
  repo 403, the stand-in refused by api.github.com).

## 7. The first orchestrated issue (step 5)
- Write `issue.md`: first line `/skill:orchestrate RohanM/agentplane`, then a tiny issue.
- `sudo -u agentplane agentctl run lead < issue.md`
- On GitHub: a pull request from `agents/lead/<slug>`, merged at the reviewed sha after `tests` passed. On
  Telegram: the outcome. `sudo -u agentplane agentctl status` shows no `lead-*` agents afterwards.
- This answers two TODOs: whether the ruleset's "restrict updates" still lets the App merge into `main`,
  and how Claude Code's tool calls through the bridge cope with 10-minute `wait-job` calls.

## Optional
- Memory under load (ADR 0032 step 1): `agentctl ps` while lead's implementer runs `tests/run.sh`, to
  retune `MAX_AGENTS` and `spawn_max`.
- A wrong `GITHUB_INSTALLATION_ID`, then `agentctl github-token`: exits 1 and a Telegram message arrives.
