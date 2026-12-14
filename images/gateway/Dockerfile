# agentgateway image. Built by `agentctl up gateway` with build args from versions.env:
#   docker build --build-arg BASE_IMAGE --build-arg AGENTGATEWAY_VERSION --build-arg AGENTGATEWAY_ASSET \
#                --build-arg AGENTGATEWAY_SHA256 -t agentplane/gateway:<ver> .
# Holds no secrets: config, state and the provider key are mounted at run time (ADR 0008).
ARG BASE_IMAGE   # from versions.env, pinned by digest; no default, so a build without it fails
FROM ${BASE_IMAGE} AS fetch
ARG AGENTGATEWAY_VERSION
ARG AGENTGATEWAY_ASSET
ARG AGENTGATEWAY_SHA256
RUN apt-get update && apt-get install -y --no-install-recommends ca-certificates curl \
 && rm -rf /var/lib/apt/lists/*
RUN curl -fsSLo /tmp/agentgateway \
      "https://github.com/agentgateway/agentgateway/releases/download/${AGENTGATEWAY_VERSION}/${AGENTGATEWAY_ASSET}" \
 && echo "${AGENTGATEWAY_SHA256}  /tmp/agentgateway" | sha256sum -c - \
 && install -m 0755 /tmp/agentgateway /usr/local/bin/agentgateway

FROM ${BASE_IMAGE}
# curl: only for `agentctl ps`, which reads the admin API (localhost inside this container) through
# `docker exec` (ADR 0014). The admin port is never published to any network.
RUN apt-get update && apt-get install -y --no-install-recommends ca-certificates tini curl \
 && rm -rf /var/lib/apt/lists/*
COPY --from=fetch /usr/local/bin/agentgateway /usr/local/bin/agentgateway
# Run as the agentplane user's uid (agentctl passes --user), so it can read the group-agentplane secret
# files and write /data. This default is only a fallback: never root.
USER 65534
ENTRYPOINT ["/usr/bin/tini", "--", "agentgateway", "-f", "/data/config.yaml"]
