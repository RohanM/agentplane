#!/usr/bin/env bash
# Egress policy for the ap-web Docker network. Idempotent; re-applied by agentplane-firewall.service
# whenever docker.service (re)starts.
# STATUS: drafted from Phase 0 research and reviewed, but NOT YET RUN. Verify with tests/smoke.sh egress-web
# (Phase 1) before starting any web-mode agent.
#
# The network must be created by install.sh as:
#   docker network create --subnet $NET_WEB_SUBNET \
#     -o com.docker.network.bridge.name=br-ap-web -o com.docker.network.bridge.enable_icc=false ap-web
#   (IPv4 only; agents also run with --sysctl net.ipv6.conf.all.disable_ipv6=1)
#
# Why ACCEPT rather than RETURN for the allowed paths: with enable_icc=false, Docker drops traffic between
# containers on the same bridge after DOCKER-USER returns. So agent<->gateway and agent<->resolver traffic
# (and its replies) must be accepted here explicitly.
set -euo pipefail

source /etc/agentplane/site.env 2>/dev/null || true
BR=br-ap-web
GW_IP="${AP_WEB_GATEWAY_IP:-172.30.10.2}"
DNS_IP="${AP_WEB_RESOLVER_IP:-172.30.10.3}"
IPT=iptables

ensure_chain() { $IPT -N "$1" 2>/dev/null || true; $IPT -F "$1"; }
ensure_jump()  { local parent=$1; shift; $IPT -C "$parent" "$@" 2>/dev/null || $IPT -I "$parent" 1 "$@"; }

$IPT -N DOCKER-USER 2>/dev/null || true

# --- Forwarded traffic entering from ap-web --------------------------------------------------------
ensure_chain AP-WEB-EGRESS
# Gateway and resolver sit on ap-web but are trusted infrastructure: not subject to agent egress policy.
$IPT -A AP-WEB-EGRESS -s "$GW_IP"  -j ACCEPT
$IPT -A AP-WEB-EGRESS -s "$DNS_IP" -j ACCEPT
$IPT -A AP-WEB-EGRESS -m conntrack --ctstate ESTABLISHED,RELATED -j ACCEPT
# Agents -> gateway (MCP, LLM, Telegram) and -> resolver.
$IPT -A AP-WEB-EGRESS -d "$GW_IP"  -p tcp -m multiport --dports 3000,4000,4100 -j ACCEPT
$IPT -A AP-WEB-EGRESS -d "$DNS_IP" -p udp --dport 53 -j ACCEPT
$IPT -A AP-WEB-EGRESS -d "$DNS_IP" -p tcp --dport 53 -j ACCEPT
# No other DNS / DoT. (DoH over 443 can't be stopped here; DNS logs are best-effort visibility.)
$IPT -A AP-WEB-EGRESS -p udp -m multiport --dports 53,853 -j DROP
$IPT -A AP-WEB-EGRESS -p tcp -m multiport --dports 53,853 -j DROP
# Private, local, metadata, CGNAT/Tailscale, multicast, reserved. 172.16/12 covers every Docker network,
# including other containers on ap-web.
for net in 0.0.0.0/8 10.0.0.0/8 100.64.0.0/10 127.0.0.0/8 169.254.0.0/16 172.16.0.0/12 \
           192.168.0.0/16 224.0.0.0/4 240.0.0.0/4; do
  $IPT -A AP-WEB-EGRESS -d "$net" -j DROP
done
# Everything else is internet: fall through to Docker's own forwarding/NAT rules.
$IPT -A AP-WEB-EGRESS -j RETURN
ensure_jump DOCKER-USER -i "$BR" -j AP-WEB-EGRESS

# --- Traffic from ap-web addressed to the host itself (bridge IP, LAN IP, any local address) -------
ensure_chain AP-WEB-INPUT
$IPT -A AP-WEB-INPUT -m conntrack --ctstate ESTABLISHED,RELATED -j ACCEPT
$IPT -A AP-WEB-INPUT -j DROP
ensure_jump INPUT -i "$BR" -j AP-WEB-INPUT

# --- IPv6: ap-web is IPv4-only; these rules are defensive ------------------------------------------
ip6tables -C INPUT -i "$BR" -j DROP 2>/dev/null || ip6tables -I INPUT 1 -i "$BR" -j DROP
if ip6tables -nL DOCKER-USER >/dev/null 2>&1; then
  ip6tables -C DOCKER-USER -i "$BR" -j DROP 2>/dev/null || ip6tables -I DOCKER-USER 1 -i "$BR" -j DROP
fi

echo "agentplane: ap-web firewall applied (gateway $GW_IP, resolver $DNS_IP)"
