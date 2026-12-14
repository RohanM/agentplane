# shellcheck shell=bash
# agentctl library, sourced by bin/agentctl (never run directly). The resolver (DNS with query logs, ADR 0004).

# ---------------------------------------------------------------- resolver
dns_docker() {
  local verb=$1; shift
  docker "$verb" "${BASE_FLAGS[@]}" --user "$INFRA_USER" \
    -v "$AP_OPT/resolver/blocky.yml:/config/blocky.yml:ro" -v "$DNS_LOG:/logs" "$@"
}

up_resolver() {
  load_site
  ensure_image "$DNS_IMAGE" resolver "BASE_IMAGE=$BASE_IMAGE" "BLOCKY_VERSION=$BLOCKY_VERSION" \
    "BLOCKY_ASSET=$BLOCKY_ASSET" "BLOCKY_SHA256=$BLOCKY_SHA256"
  install -d -m 0750 "$DNS_LOG"
  dns_docker run --rm --network none --entrypoint blocky "$DNS_IMAGE" validate --config /config/blocky.yml \
    >/dev/null || die "resolver config failed validation (see above)"
  down_one resolver
  # Port 53 as a non-root user: allow unprivileged binds from 53 up, in this container's netns only.
  dns_docker create --name ap-dns --label agentplane.role=resolver --memory 128m --pids-limit 128 \
    --sysctl net.ipv4.ip_unprivileged_port_start=53 \
    --network "name=ap-web,ip=$AP_WEB_RESOLVER_IP" \
    "$DNS_IMAGE" >/dev/null
  svc_enable resolver
  say "resolver up ($AP_WEB_RESOLVER_IP on ap-web; query log in $DNS_LOG)"
}
