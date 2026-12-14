# blocky resolver image (ADR 0004). Built by `agentctl up resolver` with build args from versions.env:
#   docker build --build-arg BASE_IMAGE --build-arg BLOCKY_VERSION --build-arg BLOCKY_ASSET \
#                --build-arg BLOCKY_SHA256 -t agentplane/resolver:<ver> .
ARG BASE_IMAGE   # from versions.env, pinned by digest; no default, so a build without it fails
FROM ${BASE_IMAGE} AS fetch
ARG BLOCKY_VERSION
ARG BLOCKY_ASSET
ARG BLOCKY_SHA256
RUN apt-get update && apt-get install -y --no-install-recommends ca-certificates curl \
 && rm -rf /var/lib/apt/lists/*
RUN curl -fsSLo /tmp/blocky.tgz \
      "https://github.com/0xERR0R/blocky/releases/download/${BLOCKY_VERSION}/${BLOCKY_ASSET}" \
 && echo "${BLOCKY_SHA256}  /tmp/blocky.tgz" | sha256sum -c - \
 && mkdir /tmp/b && tar -xzf /tmp/blocky.tgz -C /tmp/b \
 && install -m 0755 /tmp/b/blocky /usr/local/bin/blocky

FROM ${BASE_IMAGE}
RUN apt-get update && apt-get install -y --no-install-recommends ca-certificates tini \
 && rm -rf /var/lib/apt/lists/*
COPY --from=fetch /usr/local/bin/blocky /usr/local/bin/blocky
USER 65534
ENTRYPOINT ["/usr/bin/tini", "--", "blocky", "serve", "--config", "/config/blocky.yml"]
