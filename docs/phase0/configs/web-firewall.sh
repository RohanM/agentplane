#!/bin/bash
# DRAFT, NOT RUN (needs root; untested). Idempotent. Applies egress policy for Docker network ap-web.
# Network created with: docker network create --subnet 172.30.10.0/24 --gateway 172.30.10.1 \
#   -o com.docker.network.bridge.name=br-ap-web -o com.docker.network.bridge.enable_icc=false ap-web   (no --ipv6)
set -eu
BR=br-ap-web; GW=172.30.10.2; DNS=172.30.10.3
IPT=iptables
$IPT -N DOCKER-USER 2>/dev/null || true
$IPT -N AP-WEB-EGRESS 2>/dev/null || true
$IPT -F AP-WEB-EGRESS
# only traffic that enters FROM the ap-web bridge is matched, so replies to ap-web (-o br-ap-web) are untouched
$IPT -A AP-WEB-EGRESS -m conntrack --ctstate ESTABLISHED,RELATED -j RETURN
$IPT -A AP-WEB-EGRESS -d $GW  -p tcp -m multiport --dports 3000,4000,4100 -j RETURN   # gateway: MCP, LLM, Telegram
$IPT -A AP-WEB-EGRESS -d $DNS -p udp --dport 53 -j RETURN                              # logging resolver
$IPT -A AP-WEB-EGRESS -d $DNS -p tcp --dport 53 -j RETURN
$IPT -A AP-WEB-EGRESS -p udp -m multiport --dports 53,853 -j DROP                      # no DNS to other resolvers (DoH on 443 cannot be stopped here)
$IPT -A AP-WEB-EGRESS -p tcp -m multiport --dports 53,853 -j DROP
for net in 0.0.0.0/8 10.0.0.0/8 100.64.0.0/10 127.0.0.0/8 169.254.0.0/16 172.16.0.0/12 \
           192.168.0.0/16 224.0.0.0/4 240.0.0.0/4; do                                  # 172.16/12 covers 172.30.10.0/24 incl. other containers
  $IPT -A AP-WEB-EGRESS -d $net -j DROP
done
$IPT -A AP-WEB-EGRESS -j RETURN                                                        # rest = internet, falls through to Docker's rules
$IPT -C DOCKER-USER -i $BR -j AP-WEB-EGRESS 2>/dev/null || $IPT -I DOCKER-USER 1 -i $BR -j AP-WEB-EGRESS
# traffic to the HOST itself (172.30.10.1, LAN IP, any local addr) goes through INPUT, not FORWARD
$IPT -N AP-WEB-INPUT 2>/dev/null || true; $IPT -F AP-WEB-INPUT
$IPT -A AP-WEB-INPUT -m conntrack --ctstate ESTABLISHED,RELATED -j ACCEPT
$IPT -A AP-WEB-INPUT -j DROP
$IPT -C INPUT -i $BR -j AP-WEB-INPUT 2>/dev/null || $IPT -I INPUT 1 -i $BR -j AP-WEB-INPUT
# IPv6: simplest is to leave ap-web IPv4-only and run containers with --sysctl net.ipv6.conf.all.disable_ipv6=1.
# Defensive rules if Docker's ip6tables is active (DOCKER-USER exists in ip6tables only then):
if ip6tables -nL DOCKER-USER >/dev/null 2>&1; then
  ip6tables -N AP-WEB6 2>/dev/null || true; ip6tables -F AP-WEB6
  ip6tables -A AP-WEB6 -m conntrack --ctstate ESTABLISHED,RELATED -j RETURN
  for net in ::1/128 fc00::/7 fe80::/10 ff00::/8 64:ff9b::/96 2002::/16; do ip6tables -A AP-WEB6 -d $net -j DROP; done
  ip6tables -A AP-WEB6 -j RETURN
  ip6tables -C DOCKER-USER -i $BR -j AP-WEB6 2>/dev/null || ip6tables -I DOCKER-USER 1 -i $BR -j AP-WEB6
fi
ip6tables -C INPUT -i $BR -j DROP 2>/dev/null || ip6tables -I INPUT 1 -i $BR -m conntrack ! --ctstate ESTABLISHED,RELATED -j DROP
