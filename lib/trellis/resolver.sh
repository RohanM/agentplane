# shellcheck shell=bash
# trellis library, sourced by bin/trellis (never run directly). The resolver (DNS with query logs, ADR 0004).

# ---------------------------------------------------------------- resolver
dns_docker() {
  local verb=$1; shift
  infra_user
  docker "$verb" "${BASE_FLAGS[@]}" --user "$INFRA_USER" \
    -v "$TR_OPT/resolver/blocky.yml:/config/blocky.yml:ro" -v "$DNS_LOG:/logs" "$@"
}

up_resolver() {
  load_site
  dns_image_tag
  ensure_image "$DNS_IMAGE" resolver "${DNS_BUILD_ARGS[@]}"
  install -d -m 0750 "$DNS_LOG"
  dns_docker run --rm "${HELPER_LIMITS[@]}" --network none --entrypoint blocky "$DNS_IMAGE" validate --config /config/blocky.yml \
    >/dev/null || die "resolver config failed validation (see above)"
  down_one resolver
  # Port 53 as a non-root user: allow unprivileged binds from 53 up, in this container's netns only.
  dns_docker create --name tr-dns --label trellis.role=resolver --memory 128m --pids-limit 128 \
    --sysctl net.ipv4.ip_unprivileged_port_start=53 \
    --network "name=tr-web,ip=$TR_WEB_RESOLVER_IP" \
    "$DNS_IMAGE" >/dev/null
  svc_enable resolver
  say "resolver up ($TR_WEB_RESOLVER_IP on tr-web; query log in $DNS_LOG)"
}
