# pi agent image (ADR 0012). Built by agentctl with build args from versions.env:
#   docker build --build-arg NODE_IMAGE --build-arg PI_VERSION --build-arg CLAUDE_CODE_VERSION \
#     --build-arg CLAUDE_CODE_SHA256 --build-arg AGENTGATEWAY_VERSION --build-arg AGENTGATEWAY_ASSET \
#     --build-arg AGENTGATEWAY_SHA256 --build-arg GH_VERSION --build-arg GH_ASSET --build-arg GH_SHA256 \
#     -t agentplane/pi:<ver> .
# Holds no secrets. agentctl mounts the agent's models.json (the gateway URL and the agent's gateway
# token) read-only into the state directory at run time. CLAUDE_CODE_OAUTH_TOKEN below is a placeholder:
# the gateway replaces it with the operator's token on the claude-* route (ADR 0034).
#
# pi and every dependency come from package-lock.json: `npm ci` fails if any tarball's sha512 differs.
# --ignore-scripts: no install scripts run (only protobufjs has one, a no-op for us).
ARG NODE_IMAGE
FROM ${NODE_IMAGE}
ARG PI_VERSION
# Claude Code as bundled with Anthropic's Agent SDK (a dependency of pi-claude-bridge, ADR 0017): the
# lockfile pins the platform package's sha512; this also checks the binary itself and its version.
ARG CLAUDE_CODE_VERSION
ARG CLAUDE_CODE_SHA256
# The gateway's own release binary, same pin and checksum as images/gateway (ADR 0021).
ARG AGENTGATEWAY_VERSION
ARG AGENTGATEWAY_ASSET
ARG AGENTGATEWAY_SHA256
# The GitHub CLI's release binary (versions.env GH_*), for agents with a git grant (ADR 0032 step 4).
ARG GH_VERSION
ARG GH_ASSET
ARG GH_SHA256
# Tools for the agent's shell. tmux holds the interactive session (agentctl attach); tini reaps.
# shellcheck and python3-yaml: so an agent can run agentplane's own checks (ADR 0021).
# /etc/agentplane/gateway-ca is where agentctl mounts the gateway's CA for agents with a git grant (ADR 0032).
RUN apt-get update && apt-get install -y --no-install-recommends \
      ca-certificates git python3 ripgrep fd-find jq curl less procps tini tmux \
      shellcheck python3-yaml \
 && rm -rf /var/lib/apt/lists/* \
 && ln -s /usr/bin/fdfind /usr/local/bin/fd \
 && mkdir -p /etc/agentplane/gateway-ca
# agentgateway, only for `agw-validate` (agentgateway --validate-only on a rendered gateway config, with
# dummy secrets). It never runs as a gateway here: the agent holds no secrets and its network is unchanged.
RUN curl -fsSLo /tmp/agentgateway \
      "https://github.com/agentgateway/agentgateway/releases/download/${AGENTGATEWAY_VERSION}/${AGENTGATEWAY_ASSET}" \
 && echo "${AGENTGATEWAY_SHA256}  /tmp/agentgateway" | sha256sum -c - \
 && install -m 0755 /tmp/agentgateway /usr/local/bin/agentgateway \
 && rm /tmp/agentgateway \
 && test "$(agentgateway --version | jq -r .version)" = "${AGENTGATEWAY_VERSION#v}"
# gh: GitHub's REST API through the gateway's GitHub listener (GH_HOST, GH_ENTERPRISE_TOKEN: agentctl sets them
# for agents with a git grant). The release's tarball, checked against its published checksum.
RUN curl -fsSLo /tmp/gh.tar.gz "https://github.com/cli/cli/releases/download/${GH_VERSION}/${GH_ASSET}" \
 && echo "${GH_SHA256}  /tmp/gh.tar.gz" | sha256sum -c - \
 && tar -xzf /tmp/gh.tar.gz -C /tmp --strip-components=2 "${GH_ASSET%.tar.gz}/bin/gh" \
 && install -m 0755 /tmp/gh /usr/local/bin/gh \
 && rm /tmp/gh.tar.gz /tmp/gh \
 && test "$(GH_NO_UPDATE_NOTIFIER=1 gh --version | head -1 | cut -d' ' -f3)" = "${GH_VERSION#v}"
# pi's find tool looks for `fd` and `rg` on PATH (Debian names fd's binary fdfind); offline it can't
# download its own.
WORKDIR /opt/pi
COPY package.json package-lock.json ./
RUN npm ci --ignore-scripts --omit=dev --no-audit --no-fund \
 && npm cache clean --force \
 && test "$(node_modules/.bin/pi --version)" = "${PI_VERSION}" \
 && cc=node_modules/@anthropic-ai/claude-agent-sdk-linux-x64/claude \
 && echo "${CLAUDE_CODE_SHA256}  $cc" | sha256sum -c - \
 && test "$(HOME=/tmp DISABLE_AUTOUPDATER=1 $cc --version)" = "${CLAUDE_CODE_VERSION} (Claude Code)"
COPY tmux.conf /etc/agentplane/tmux.conf
# The skill library (ADR 0033), root-owned and on the read-only rootfs. Profiles choose skills by name;
# agentplane-pi passes each as --skill.
COPY skills /opt/agentplane/skills
# Every pi agent's standard set (agentplane-pi): pstack, vendored by bin/vendor-pstack, with the pi adapter
# its skills are pointed at; the subagent tool's agents; and pi's own subagent extension, patched to start
# subagents through agentplane-pi. A patch that no longer applies (a pi upgrade) fails the build.
COPY pstack /opt/agentplane/pstack
COPY pstack-pi.md /opt/agentplane/pstack/docs/harness/pi.md
COPY subagents /opt/agentplane/subagents
COPY subagent.patch /tmp/subagent.patch
RUN git -C /opt/pi/node_modules/@earendil-works/pi-coding-agent/examples/extensions/subagent apply -p1 /tmp/subagent.patch \
 && rm /tmp/subagent.patch
COPY --chmod=0755 agentplane-pi pi-session pi-loop agw-validate /usr/local/bin/
RUN useradd --uid 10001 --create-home --home-dir /home/pi --shell /bin/bash pi \
 && mkdir -p /workspace && chown pi:pi /workspace
# PI_OFFLINE: no startup calls to pi.dev (version check, model catalog refresh). The rootfs is
# read-only; HOME is a tmpfs and the agent directory (sessions, auth.json, models-store.json) is the
# agent's state volume. The placeholder token has a setup-token's shape, so Claude Code runs as a
# subscription client and sends the OAuth anthropic-beta value; Anthropic accepts no request with it.
ENV PATH=/opt/pi/node_modules/.bin:$PATH \
    PI_OFFLINE=1 PI_SKIP_VERSION_CHECK=1 \
    CLAUDE_CODE_OAUTH_TOKEN=sk-ant-oat01-agentplane-placeholder-not-a-token \
    PI_CODING_AGENT_DIR=/home/pi/.pi/agent AGENTPLANE_SUBAGENTS_DIR=/opt/agentplane/subagents \
    NPM_CONFIG_UPDATE_NOTIFIER=false GH_NO_UPDATE_NOTIFIER=1 GH_NO_EXTENSION_UPDATE_NOTIFIER=1 GH_TELEMETRY=0 \
    GH_PROMPT_DISABLED=1 \
    TERM=xterm-256color
USER 10001
WORKDIR /workspace
ENTRYPOINT ["/usr/bin/tini", "--"]
CMD ["pi-session"]
