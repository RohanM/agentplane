#!/usr/bin/env bash
# Firewall for the agent bridges (ap-web, ap-sealed). Idempotent; re-applied by agentplane-firewall.service
# whenever docker.service (re)starts.
# STATUS: verified on the host 2026-12-09, incl. a Docker restart (docs/architecture.md, Phase 1 item 11).
# After changing it, re-run that check from the clone (it reads versions.env relative to itself):
#   git show 114da14:tests/firewall-check.sh > tests/firewall-check.sh && sudo bash tests/firewall-check.sh
#
# The networks are created (and their options verified) by install.sh:
#   ap-web:    br-ap-web,    enable_icc=false, --ip-range $NET_WEB_DYNAMIC_RANGE
#   ap-sealed: br-ap-sealed, enable_icc=false, --ip-range $NET_SEALED_DYNAMIC_RANGE, --internal
#   (IPv4 only; agents also run with --sysctl net.ipv6.conf.all.disable_ipv6=1)
#
# Trust model: no rule trusts a *source* address on an agent bridge. Agents can be assumed able to spoof
# their source IP, so every ACCEPT is keyed on destination (+ port) or on conntrack state. The gateway and
# resolver get no special egress rights from sitting on ap-web: the gateway's own egress is via ap-egress,
# and the resolver's upstreams are DoH over 443 (resolver/blocky.yml), which the internet rule allows.
#
# Why ACCEPT rather than RETURN for the allowed internal paths: with enable_icc=false, Docker drops traffic
# between containers on the same bridge after DOCKER-USER returns. So agent->gateway and agent->resolver
# traffic (and its replies) must be accepted here explicitly.
set -euo pipefail

SITE_ENV=/etc/agentplane/site.env
IPT="iptables -w"
IP6T="ip6tables -w"
GW_PORTS=3000,4000,4100          # MCP, LLM, Telegram routes on the gateway
LOG_LIMIT=(-m limit --limit 6/min --limit-burst 20)

die() { echo "agentplane-firewall: error: $*" >&2; exit 1; }

# --- Load and validate site config: fail closed, never fall back to defaults ------------------------
[[ -r "$SITE_ENV" ]] || die "$SITE_ENV missing (installed by install.sh --site)"
# shellcheck disable=SC1090
source "$SITE_ENV"
for v in NET_WEB_SUBNET NET_WEB_DYNAMIC_RANGE AP_WEB_GATEWAY_IP AP_WEB_RESOLVER_IP \
         NET_SEALED_SUBNET NET_SEALED_DYNAMIC_RANGE AP_SEALED_GATEWAY_IP; do
  [[ -n "${!v:-}" ]] || die "$v is not set in $SITE_ENV"
done

valid_ip() {
  local o oct='(0|[1-9][0-9]{0,2})'   # no leading zeros: some parsers read them as octal
  [[ $1 =~ ^$oct\.$oct\.$oct\.$oct$ ]] || return 1
  for o in "${BASH_REMATCH[@]:1}"; do (( 10#$o <= 255 )) || return 1; done
}
ip2int() { local a b c d; IFS=. read -r a b c d <<<"$1"; echo $(( (10#$a << 24) | (10#$b << 16) | (10#$c << 8) | 10#$d )); }
valid_cidr() { [[ $1 == */* ]] && valid_ip "${1%/*}" && [[ ${1#*/} =~ ^[0-9]{1,2}$ ]] && (( ${1#*/} <= 32 )); }
# in_cidr IP CIDR
in_cidr() {
  local len=${2#*/} mask ip net
  mask=$(( len == 0 ? 0 : (0xFFFFFFFF << (32 - len)) & 0xFFFFFFFF ))
  ip=$(ip2int "$1"); net=$(ip2int "${2%/*}")
  (( (ip & mask) == (net & mask) ))
}
# check_net SUBNET_VAR RANGE_VAR FIXED_IP_VAR...: range inside subnet; fixed IPs inside subnet, outside range.
check_net() {
  local subnet=${!1} range=${!2} v ip
  valid_cidr "$subnet" || die "$1=$subnet is not an IPv4 CIDR"
  valid_cidr "$range"  || die "$2=$range is not an IPv4 CIDR"
  { in_cidr "${range%/*}" "$subnet" && (( ${range#*/} > ${subnet#*/} )); } \
    || die "$2=$range must be a strict sub-range of $1=$subnet"
  shift 2
  for v in "$@"; do
    ip=${!v}
    valid_ip "$ip"            || die "$v=$ip is not an IPv4 address"
    in_cidr "$ip" "$subnet"   || die "$v=$ip is outside $subnet"
    ! in_cidr "$ip" "$range"  || die "$v=$ip is inside the dynamic range $range (an agent could be given it)"
  done
}
check_net NET_WEB_SUBNET    NET_WEB_DYNAMIC_RANGE    AP_WEB_GATEWAY_IP AP_WEB_RESOLVER_IP
check_net NET_SEALED_SUBNET NET_SEALED_DYNAMIC_RANGE AP_SEALED_GATEWAY_IP
[[ $AP_WEB_GATEWAY_IP != "$AP_WEB_RESOLVER_IP" ]] || die "AP_WEB_GATEWAY_IP and AP_WEB_RESOLVER_IP are equal"

# The bridges must exist, or -i rules would silently match nothing. (Docker creates the Linux bridge when
# the network is created; TODO verify in Phase 1 that this holds before any container attaches.)
for br in br-ap-web br-ap-sealed; do
  ip link show dev "$br" >/dev/null 2>&1 || die "bridge $br does not exist (run install.sh)"
done

# --- Helpers ----------------------------------------------------------------------------------------
ensure_chain() { $IPT -N "$1" 2>/dev/null || true; $IPT -F "$1"; }
ensure_jump()  { local parent=$1; shift; $IPT -C "$parent" "$@" 2>/dev/null || $IPT -I "$parent" 1 "$@"; }
# log_drop CHAIN PREFIX MATCH...: append a rate-limited LOG and a DROP for MATCH.
log_drop() {
  local chain=$1 prefix=$2; shift 2
  $IPT -A "$chain" "$@" "${LOG_LIMIT[@]}" -j LOG --log-prefix "$prefix " --log-level warning
  $IPT -A "$chain" "$@" -j DROP
}
# input_guard BRIDGE CHAIN: nothing on the bridge may open connections to the host itself.
input_guard() {
  ensure_chain "$2"
  $IPT -A "$2" -m conntrack --ctstate ESTABLISHED,RELATED -j ACCEPT
  log_drop "$2" "ap-drop $1>host:"
  ensure_jump INPUT -i "$1" -j "$2"
}
# IPv6: the bridges are IPv4-only; these rules are defensive.
ip6_guard() {
  $IP6T -C INPUT -i "$1" -j DROP 2>/dev/null || $IP6T -I INPUT 1 -i "$1" -j DROP
  if $IP6T -nL DOCKER-USER >/dev/null 2>&1; then
    $IP6T -C DOCKER-USER -i "$1" -j DROP 2>/dev/null || $IP6T -I DOCKER-USER 1 -i "$1" -j DROP
  fi
}

$IPT -N DOCKER-USER 2>/dev/null || true

# --- ap-web: forwarded traffic entering from the bridge ---------------------------------------------
ensure_chain AP-WEB-EGRESS
$IPT -A AP-WEB-EGRESS -m conntrack --ctstate ESTABLISHED,RELATED -j ACCEPT
# Agents -> gateway (MCP, LLM, Telegram) and -> resolver.
$IPT -A AP-WEB-EGRESS -d "$AP_WEB_GATEWAY_IP"  -p tcp -m multiport --dports "$GW_PORTS" -j ACCEPT
$IPT -A AP-WEB-EGRESS -d "$AP_WEB_RESOLVER_IP" -p udp --dport 53 -j ACCEPT
$IPT -A AP-WEB-EGRESS -d "$AP_WEB_RESOLVER_IP" -p tcp --dport 53 -j ACCEPT
# No other DNS / DoT, from anything on the bridge (the resolver included: its upstreams are DoH).
# (DoH over 443 can't be stopped here; DNS logs are best-effort visibility.)
log_drop AP-WEB-EGRESS "ap-drop web-dns:" -p udp -m multiport --dports 53,853
log_drop AP-WEB-EGRESS "ap-drop web-dns:" -p tcp -m multiport --dports 53,853
# Private, local, metadata, CGNAT/Tailscale, multicast, reserved. 172.16/12 covers every Docker network,
# including other containers on ap-web.
for net in 0.0.0.0/8 10.0.0.0/8 100.64.0.0/10 127.0.0.0/8 169.254.0.0/16 172.16.0.0/12 \
           192.168.0.0/16 224.0.0.0/4 240.0.0.0/4; do
  log_drop AP-WEB-EGRESS "ap-drop web-private:" -d "$net"
done
# Everything else is internet: fall through to Docker's own forwarding/NAT rules.
$IPT -A AP-WEB-EGRESS -j RETURN
ensure_jump DOCKER-USER -i br-ap-web -j AP-WEB-EGRESS
input_guard br-ap-web AP-WEB-INPUT
ip6_guard br-ap-web

# --- ap-sealed: only the gateway's ports are reachable -----------------------------------------------
# --internal already stops routing off the bridge; this restricts traffic *on* it (icc=false) to
# agent -> gateway, and keeps agents off the host's own services.
ensure_chain AP-SEALED-FWD
$IPT -A AP-SEALED-FWD -m conntrack --ctstate ESTABLISHED,RELATED -j ACCEPT
$IPT -A AP-SEALED-FWD -d "$AP_SEALED_GATEWAY_IP" -p tcp -m multiport --dports "$GW_PORTS" -j ACCEPT
log_drop AP-SEALED-FWD "ap-drop sealed:"
ensure_jump DOCKER-USER -i br-ap-sealed -j AP-SEALED-FWD
input_guard br-ap-sealed AP-SEALED-INPUT
ip6_guard br-ap-sealed

echo "agentplane: firewall applied (web: gateway $AP_WEB_GATEWAY_IP, resolver $AP_WEB_RESOLVER_IP;" \
     "sealed: gateway $AP_SEALED_GATEWAY_IP)"
