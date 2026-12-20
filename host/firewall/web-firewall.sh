#!/usr/bin/env bash
# Firewall for the agent bridges (tr-web, tr-sealed), and for the broker's port on the host (ADR 0032).
# Idempotent; re-applied by trellis-firewall.service whenever docker.service (re)starts.
#   web-firewall.sh            apply the rules (root)
#   web-firewall.sh --check    exit 0 only if the rules from the last apply are all still in place (root;
#                              the ExecStartPre of the gateway, resolver and agent units, ADR 0024)
#   web-firewall.sh --dry-run [SITE_ENV]
#                              validate site.env (default /etc/trellis/site.env) and print the
#                              iptables-restore input; changes nothing (install.sh runs it on the site.env
#                              it is about to install)
#
# Applying is atomic (ADR 0024): our chains are rebuilt in one `iptables-restore --noflush` commit, so a
# failure anywhere leaves the previous rules in place, and there is never a moment with an empty chain.
# STATUS: verified on the host 2026-12-09, incl. a Docker restart (docs/architecture.md, Phase 1 item 11).
# After changing it, re-run the checks from the clone, against the live gateway and resolver (ADR 0031):
#   sudo tests/smoke.sh host network-web network-sealed firewall-reload
# (The original check, with stand-ins for the gateway and resolver: git show 114da14:tests/firewall-check.sh)
#
# The networks are created (and their options verified) by install.sh:
#   tr-web:    br-tr-web,    enable_icc=false, --ip-range $NET_WEB_DYNAMIC_RANGE
#   tr-sealed: br-tr-sealed, enable_icc=false, --ip-range $NET_SEALED_DYNAMIC_RANGE, --internal
#   (IPv4 only: the networks have no IPv6 subnet, and ip6_guard below drops IPv6 from both bridges. Agents
#   don't set net.ipv6.conf.all.disable_ipv6=1 (review F11: this line used to say they did). TODO: whether
#   runsc accepts that sysctl is unverified; check before adding it to BASE_FLAGS, as trellis:
#   docker run --rm --runtime=runsc --network tr-web --sysctl net.ipv6.conf.all.disable_ipv6=1 <zc image> true)
#
# Trust model: no rule trusts a *source* address on an agent bridge. Agents can be assumed able to spoof
# their source IP, so every ACCEPT is keyed on destination (+ port) or on conntrack state. The gateway and
# resolver get no special egress rights from sitting on tr-web: the gateway's own egress is via tr-egress,
# and the resolver's upstreams are DoH over 443 (resolver/blocky.yml), which the internet rule allows.
#
# The broker (bin/broker.py) listens on the host's tr-mcp address, port BROKER_PORT, and trusts the caller
# named in the header the gateway sets. So only the gateway may reach it: connections to that port are
# accepted from br-tr-mcp alone (where only the gateway is attached), and dropped from anywhere else, the
# host's own processes and the agent bridges included. Tendril's port (ADR 0039), a second MCP target of the
# gateway trusting the same header, goes through the same chain.
#
# Why ACCEPT rather than RETURN for the allowed internal paths: with enable_icc=false, Docker drops traffic
# between containers on the same bridge after DOCKER-USER returns. So agent->gateway and agent->resolver
# traffic (and its replies) must be accepted here explicitly.
set -euo pipefail

SITE_ENV=/etc/trellis/site.env
# Written after every successful apply: `iptables -S` of our chains, compared by --check. On /run, so it is
# gone after a reboot until the firewall unit has run again.
STATE=/run/trellis-firewall.rules
IPT="iptables -w"
IP6T="ip6tables -w"
GW_PORTS=3000,4000,4100,4200     # MCP, LLM, Telegram and GitHub (ADR 0032) routes on the gateway
BROKER_PORT=3100                 # bin/broker.py PORT, bin/render.py BROKER_PORT
TENDRIL_PORT=3101                # bin/render.py TENDRIL_PORT (ADR 0039): guarded whether or not the site has Tendril
LOG_LIMIT="-m limit --limit 6/min --limit-burst 20"
# parent chain | match | our chain (uninstall.sh has the same list)
JUMPS=("DOCKER-USER|-i br-tr-web|TR-WEB-EGRESS" "INPUT|-i br-tr-web|TR-WEB-INPUT"
       "DOCKER-USER|-i br-tr-sealed|TR-SEALED-FWD" "INPUT|-i br-tr-sealed|TR-SEALED-INPUT"
       "INPUT|-p tcp --dport $BROKER_PORT|TR-BROKER-INPUT" "INPUT|-p tcp --dport $TENDRIL_PORT|TR-BROKER-INPUT")

die() { echo "trellis-firewall: error: $*" >&2; exit 1; }

MODE=apply
USAGE="usage: web-firewall.sh [--check|--dry-run [SITE_ENV]]"
case "${1:-}" in
  "") ;;
  --check) MODE=check ;;
  --dry-run) MODE=dry-run; [[ $# -lt 2 ]] || SITE_ENV=$2 ;;
  *) die "$USAGE" ;;
esac
if [[ $MODE == dry-run ]]; then (( $# <= 2 )) || die "$USAGE"; else (( $# <= 1 )) || die "$USAGE"; fi

# our_rules: `iptables -S` of our chains, in a fixed order.
our_rules() {
  local spec parent match ch
  for spec in "${JUMPS[@]}"; do
    IFS='|' read -r parent match ch <<<"$spec"
    $IPT -S "$ch"
  done
}

# --check: the jumps into our chains exist, and the chains hold exactly what the last apply put there.
# Needs no site config: it compares against the snapshot, so it can't disagree with the script's own
# output formatting. Fails closed: no snapshot (e.g. after a reboot, before the unit ran) is a failure.
if [[ $MODE == check ]]; then
  [[ -r $STATE ]] || die "no record of an applied firewall ($STATE); run: systemctl reload-or-restart trellis-firewall"
  for spec in "${JUMPS[@]}"; do
    IFS='|' read -r parent match ch <<<"$spec"
    # shellcheck disable=SC2086   # match is several words, and none is a glob
    $IPT -C "$parent" $match -j "$ch" 2>/dev/null || die "jump $parent $match -j $ch is missing"
  done
  for br in br-tr-web br-tr-sealed; do
    $IP6T -C INPUT -i "$br" -j DROP 2>/dev/null || die "ip6tables INPUT drop for $br is missing"
  done
  current=$(our_rules) || die "can't list our chains"
  [[ "$current" == "$(<"$STATE")" ]] || die "our chains differ from the last apply (compare iptables -S with $STATE)"
  exit 0
fi

# --- Load and validate site config: fail closed, never fall back to defaults ------------------------
[[ -r "$SITE_ENV" ]] || die "$SITE_ENV missing (installed by install.sh --site)"
# shellcheck disable=SC1090
source "$SITE_ENV"
for v in NET_WEB_SUBNET NET_WEB_DYNAMIC_RANGE TR_WEB_GATEWAY_IP TR_WEB_RESOLVER_IP \
         NET_SEALED_SUBNET NET_SEALED_DYNAMIC_RANGE TR_SEALED_GATEWAY_IP NET_MCP_SUBNET; do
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
check_net NET_WEB_SUBNET    NET_WEB_DYNAMIC_RANGE    TR_WEB_GATEWAY_IP TR_WEB_RESOLVER_IP
check_net NET_SEALED_SUBNET NET_SEALED_DYNAMIC_RANGE TR_SEALED_GATEWAY_IP
[[ $TR_WEB_GATEWAY_IP != "$TR_WEB_RESOLVER_IP" ]] || die "TR_WEB_GATEWAY_IP and TR_WEB_RESOLVER_IP are equal"
valid_cidr "$NET_MCP_SUBNET" || die "NET_MCP_SUBNET=$NET_MCP_SUBNET is not an IPv4 CIDR"

# The bridges must exist, or -i rules would silently match nothing. (Docker creates the Linux bridge when
# the network is created; TODO verify in Phase 1 that this holds before any container attaches.)
# At boot dockerd may still be restoring them when this runs (review F1), so wait up to 60s.
# TODO: verify on a reboot: `journalctl -b -u trellis-firewall` shows "firewall applied".
if [[ $MODE == apply ]]; then
  for br in br-tr-web br-tr-sealed; do
    for _ in {1..60}; do ip link show dev "$br" >/dev/null 2>&1 && break; sleep 1; done
    ip link show dev "$br" >/dev/null 2>&1 || die "bridge $br does not exist (run install.sh)"
  done
fi

# --- Helpers ----------------------------------------------------------------------------------------
# The rules are collected as iptables-restore input (filter table): chain declarations in C, rules in R,
# committed together at the end.
C="" R=""
r() { R+="$*"$'\n'; }
# chain NAME: declare our chain. With --noflush, declaring an existing chain empties it inside the same
# commit (iptables 1.8.10: nft.c nft_chain_restore, iptables-restore.c for legacy), so it is rebuilt, not
# appended to, and never seen empty.
chain() { C+=":$1 - [0:0]"$'\n'; }
# jump PARENT MATCH... -j CHAIN: insert the jump at the top of PARENT, in the same commit, unless it is
# there already (checked now; xtables lock -w keeps other iptables users out while we run).
jump() {
  local parent=$1; shift
  if [[ $MODE == dry-run ]] || ! $IPT -C "$parent" "$@" 2>/dev/null; then r "-I $parent 1 $*"; fi
}
# log_drop CHAIN PREFIX MATCH...: a rate-limited LOG and a DROP for MATCH.
log_drop() {
  local chain=$1 prefix=$2 match; shift 2
  match=${*:+$* }
  r "-A $chain $match$LOG_LIMIT -j LOG --log-prefix \"$prefix \" --log-level warning"
  r "-A $chain $match-j DROP"
}
# input_guard BRIDGE CHAIN: nothing on the bridge may open connections to the host itself.
input_guard() {
  chain "$2"
  r "-A $2 -m conntrack --ctstate ESTABLISHED,RELATED -j ACCEPT"
  log_drop "$2" "tr-drop $1>host:"
  jump INPUT -i "$1" -j "$2"
}
# IPv6: the bridges are IPv4-only; these rules are defensive. Single inserts, never flushed, so they need
# no atomic swap.
ip6_guard() {
  $IP6T -C INPUT -i "$1" -j DROP 2>/dev/null || $IP6T -I INPUT 1 -i "$1" -j DROP
  if $IP6T -nL DOCKER-USER >/dev/null 2>&1; then
    $IP6T -C DOCKER-USER -i "$1" -j DROP 2>/dev/null || $IP6T -I DOCKER-USER 1 -i "$1" -j DROP
  fi
}

# DOCKER-USER is Docker's; create it if Docker hasn't yet, but never declare it below (that would flush it).
[[ $MODE == dry-run ]] || $IPT -N DOCKER-USER 2>/dev/null || true

# --- tr-web: forwarded traffic entering from the bridge ---------------------------------------------
chain TR-WEB-EGRESS
r "-A TR-WEB-EGRESS -m conntrack --ctstate ESTABLISHED,RELATED -j ACCEPT"
# Agents -> gateway (MCP, LLM, Telegram, GitHub) and -> resolver.
r "-A TR-WEB-EGRESS -d $TR_WEB_GATEWAY_IP -p tcp -m multiport --dports $GW_PORTS -j ACCEPT"
r "-A TR-WEB-EGRESS -d $TR_WEB_RESOLVER_IP -p udp --dport 53 -j ACCEPT"
r "-A TR-WEB-EGRESS -d $TR_WEB_RESOLVER_IP -p tcp --dport 53 -j ACCEPT"
# No other DNS / DoT, from anything on the bridge (the resolver included: its upstreams are DoH).
# (DoH over 443 can't be stopped here; DNS logs are best-effort visibility.)
log_drop TR-WEB-EGRESS "tr-drop web-dns:" -p udp -m multiport --dports 53,853
log_drop TR-WEB-EGRESS "tr-drop web-dns:" -p tcp -m multiport --dports 53,853
# Private, local, metadata, CGNAT/Tailscale, multicast, reserved. 172.16/12 covers every Docker network,
# including other containers on tr-web.
for net in 0.0.0.0/8 10.0.0.0/8 100.64.0.0/10 127.0.0.0/8 169.254.0.0/16 172.16.0.0/12 \
           192.168.0.0/16 224.0.0.0/4 240.0.0.0/4; do
  log_drop TR-WEB-EGRESS "tr-drop web-private:" -d "$net"
done
# Everything else is internet: fall through to Docker's own forwarding/NAT rules.
r "-A TR-WEB-EGRESS -j RETURN"
jump DOCKER-USER -i br-tr-web -j TR-WEB-EGRESS
input_guard br-tr-web TR-WEB-INPUT

# --- tr-sealed: only the gateway's ports are reachable -----------------------------------------------
# --internal already stops routing off the bridge; this restricts traffic *on* it (icc=false) to
# agent -> gateway, and keeps agents off the host's own services.
chain TR-SEALED-FWD
r "-A TR-SEALED-FWD -m conntrack --ctstate ESTABLISHED,RELATED -j ACCEPT"
r "-A TR-SEALED-FWD -d $TR_SEALED_GATEWAY_IP -p tcp -m multiport --dports $GW_PORTS -j ACCEPT"
log_drop TR-SEALED-FWD "tr-drop sealed:"
jump DOCKER-USER -i br-tr-sealed -j TR-SEALED-FWD
input_guard br-tr-sealed TR-SEALED-INPUT

# --- The broker and Tendril: their ports on the host, from the gateway's network alone (ADR 0032, 0039)
# The broker binds the host's address on br-tr-mcp, inside NET_MCP_SUBNET. A missing bridge fails closed:
# the ACCEPT then matches nothing.
chain TR-BROKER-INPUT
r "-A TR-BROKER-INPUT -i br-tr-mcp -d $NET_MCP_SUBNET -j ACCEPT"
log_drop TR-BROKER-INPUT "tr-drop broker:"
jump INPUT -p tcp --dport "$BROKER_PORT" -j TR-BROKER-INPUT
jump INPUT -p tcp --dport "$TENDRIL_PORT" -j TR-BROKER-INPUT

INPUT_RULES=$'*filter\n'"$C$R"$'COMMIT\n'
if [[ $MODE == dry-run ]]; then
  printf '%s' "$INPUT_RULES"
  exit 0
fi

# --- Commit: all of the above, or nothing -------------------------------------------------------------
printf '%s' "$INPUT_RULES" | iptables-restore -w --noflush \
  || die "iptables-restore failed; the previous rules (if any) are unchanged"
ip6_guard br-tr-web
ip6_guard br-tr-sealed
(umask 077; our_rules >"$STATE.tmp" && mv -f "$STATE.tmp" "$STATE") || die "can't record the applied rules in $STATE"

echo "trellis: firewall applied (web: gateway $TR_WEB_GATEWAY_IP, resolver $TR_WEB_RESOLVER_IP;" \
     "sealed: gateway $TR_SEALED_GATEWAY_IP; broker and Tendril: ports $BROKER_PORT, $TENDRIL_PORT from br-tr-mcp)"
