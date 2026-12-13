# 0012: pi agents

Date: 2026-12-13 · Status: accepted (first agent live 2026-12-13)

## Context
[pi](https://pi.dev/) (github.com/earendil-works/pi, npm `@earendil-works/pi-coding-agent`, MIT) is a
minimal, extensible terminal coding agent. It's a CLI and SDK, with no daemon or chat channel; it has
interactive (TUI), one-shot (`--print`), JSON and RPC modes. It has no approval prompts (ADR 0011 makes
that the norm anyway). OpenCode Go is a built-in provider, and pi is one of the clients OpenCode's Go docs
name. We want a pi agent to experiment with, driven both interactively and with one-shot tasks.

## Decision
- **A second agent kind**, set by `kind: pi` in the profile (`kind: zeroclaw` is the default). Profiles
  `pi-web` and `pi-sealed` use the existing networks, firewall and resolver. Containers are `pi-<name>`,
  supervised by `agentplane-pi@<name>.service` (ZeroClaw's stay `zc-<name>` / `agentplane-agent@`).
- **Image** (`images/pi`): `NODE_IMAGE` pinned by digest; pi and every dependency installed with `npm ci
  --ignore-scripts` from a committed `package-lock.json`, which checks each tarball's sha512. `versions.env`
  holds `PI_VERSION`; the build fails if the installed pi reports another version. Not the
  `curl | sh` installer or a plain `npm -g` (no dependency pinning there).
- **LLM:** pi's built-in `opencode-go` provider with only `baseUrl` changed, to `http://gateway:4000/v1`,
  in a `models.json` that agentctl renders (key: the agent's gateway token) and mounts read-only. Keeping
  the built-in provider id matters: pi sends its per-conversation `x-opencode-session` only for that id.
  The gateway now keeps a client's own `x-opencode-session` and adds its per-agent one only when it's
  missing (ZeroClaw), and still sets the User-Agent. Tested against a mock 2026-12-13: same id across
  `--continue`, a new one per conversation, the Go key swapped in, 401 on a wrong token.
- **Driving it:** the container runs a tmux session (`pi-session`) with pi's TUI in window 1, restarted if
  pi exits. `agentctl attach <agent>` joins it (`Ctrl-b d` detaches); `agentctl run <agent> [--json] <
  task.md` runs a one-shot `pi --print` (or `--mode json`) in the same container, with the task on stdin,
  never as arguments.
- **State:** `PI_CODING_AGENT_DIR=/home/pi/.pi/agent` is the state volume (sessions, `auth.json`,
  `models-store.json`); HOME is a tmpfs. `PI_OFFLINE=1`: no startup calls to pi.dev.
- **Spawn check:** pi, like ZeroClaw, only warns about a malformed `models.json` and exits 0, so `spawn`
  runs `pi --list-models <model>` offline in the real mount layout and fails on any warning or a missing
  model.
- **Not yet:** pi packages and extensions (a package of our own, after nateberkopec/agent-stuff's layout,
  is the next step), MCP (no gateway backends yet), and messaging between agents (deferred: pi-messenger
  and pi-intercom both need state shared between containers, which the isolation model doesn't allow).

## Consequences
- Only models that pi calls over `openai-completions` work through the gateway's OpenAI route (e.g.
  `deepseek-v4.1-flash`, `glm-5.3`, `kimi-k3`). Go models that pi reaches over `anthropic-messages`,
  `openai-responses` or `google-generative-ai` would need their own gateway routes.
- `/share` and `/bug` upload sessions to pi's services; in `web` mode they work like any other egress.
- pi extensions run with the agent's full permissions inside the container: add only reviewed ones,
  baked into the image.
- **Verified on the host 2026-12-13** (`agentctl spawn pi-web pi`): the image builds; pi runs under gVisor
  with the read-only rootfs (~110 MiB idle); `attach` (tmux) and `run` work through
  `sudo -u agentplane agentctl`. Prompt caching works: the second call of a conversation read 1,536 of
  1,681 input tokens from cache, while a new conversation started at 256.
- `attach` passes TERM only if the image has its terminfo (bookworm has no `xterm-ghostty`); others get
  `xterm-256color`.
- Still to check: whether Ctrl-C on `agentctl run` stops the pi process inside the container
  (`docker exec` without a TTY doesn't forward signals); Shift+Enter through tmux (may need
  `terminal-features 'xterm*:extkeys'`). ~~Image tags carry only the pi version, so changes to
  `images/pi/` files don't trigger a rebuild yet.~~ Tags include a hash of the image directory (ADR 0014).
