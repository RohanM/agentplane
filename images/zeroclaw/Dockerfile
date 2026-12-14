# ZeroClaw agent image. Built by agentctl/CI with build args taken from versions.env:
#   docker build --build-arg BASE_IMAGE --build-arg ZEROCLAW_VERSION \
#                --build-arg ZEROCLAW_ASSET --build-arg ZEROCLAW_SHA256 -t agentplane/zeroclaw:<ver> .
# Holds no secrets. The config is mounted at runtime and contains only the agent's gateway token; a
# Claude-enabled agent also gets CLAUDE_CODE_OAUTH_TOKEN in its environment at run time (ADR 0009).
# TODO (ADR 0009): install the pinned Claude Code binary (CLAUDE_CODE_VERSION/SHA256), auto-update off.
ARG BASE_IMAGE   # from versions.env, pinned by digest; no default, so a build without it fails
FROM ${BASE_IMAGE} AS fetch
ARG ZEROCLAW_VERSION
ARG ZEROCLAW_ASSET
ARG ZEROCLAW_SHA256
RUN apt-get update && apt-get install -y --no-install-recommends ca-certificates curl \
 && rm -rf /var/lib/apt/lists/*
RUN curl -fsSLo /tmp/zc.tgz \
      "https://github.com/zeroclaw-labs/zeroclaw/releases/download/${ZEROCLAW_VERSION}/${ZEROCLAW_ASSET}" \
 && echo "${ZEROCLAW_SHA256}  /tmp/zc.tgz" | sha256sum -c - \
 && mkdir /tmp/zc && tar -xzf /tmp/zc.tgz -C /tmp/zc \
 && install -m 0755 "$(find /tmp/zc -type f -name zeroclaw | head -1)" /usr/local/bin/zeroclaw

FROM ${BASE_IMAGE}
# Tools available to the agent's shell. TODO: confirm the list (docs/architecture.md §8).
RUN apt-get update && apt-get install -y --no-install-recommends \
      ca-certificates git python3 ripgrep jq curl less procps tini \
 && rm -rf /var/lib/apt/lists/*
COPY --from=fetch /usr/local/bin/zeroclaw /usr/local/bin/zeroclaw
RUN useradd --uid 10001 --create-home --home-dir /home/zc --shell /bin/bash zc \
 && mkdir -p /workspace && chown zc:zc /workspace
USER 10001
WORKDIR /workspace
ENTRYPOINT ["/usr/bin/tini", "--", "zeroclaw"]
CMD ["daemon"]
