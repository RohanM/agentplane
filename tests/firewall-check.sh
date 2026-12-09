#!/usr/bin/env bash
# TEMPORARY Phase 1 check of the agent-bridge firewall (host/firewall/web-firewall.sh). Delete this file
# once the checks have moved into tests/smoke.sh against a real gateway and resolver.
#
#   sudo ./tests/firewall-check.sh                  run the web and sealed checks
#   sudo ./tests/firewall-check.sh --restart-docker also restart Docker (bounces every container on the
#                                                   host) and check that the rules come back
#
# Runs as root: it needs Docker, iptables and (optionally) a Docker restart. It starts throwaway containers
# with the agent flags (runsc, read-only, cap-drop ALL, no-new-privileges, uid 10001), labelled
# agentplane-smoke=1, and removes them on exit. The gateway and resolver don't exist yet, so stand-in
# listeners take their fixed IPs. It briefly listens on TCP port 47001 on all host addresses.
# It builds agentplane/smoketest:local (BASE_IMAGE + python3); remove it with docker rmi when done.
#
# A "blocked" check passes on anything but a completed connection (timeout, refused, unreachable). Each
# group has a control from the host showing the target is reachable when the firewall isn't in the way;
# without a passing control a blocked result proves nothing, and the check reports SKIP.
set -euo pipefail

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
# shellcheck source=SCRIPTDIR/../versions.env
source "$REPO_DIR/versions.env"

RESTART=0
for a in "$@"; do
  case "$a" in
    --restart-docker) RESTART=1 ;;
    -h|--help) sed -n '2,7p' "$0"; exit 0 ;;
    *) echo "unknown argument: $a" >&2; exit 2 ;;
  esac
done
[[ $EUID -eq 0 ]] || { echo "run as root: sudo $0" >&2; exit 1; }
# shellcheck disable=SC1091
source /etc/agentplane/site.env

IMAGE=agentplane/smoketest:local
LABEL=agentplane-smoke=1
HOST_PORT=47001      # host listener (INPUT checks)
GW_OTHER_PORT=47002  # a port the stand-in gateway listens on that agents must NOT reach
UDP_PORT=47003       # listener on ap-egress for the spoofing check

# One probe program, used inside containers and on the host. Prints one word.
PROBE=$(cat <<'PY'
import socket, sys, threading

def classify(fn):
    try:
        return fn()
    except socket.timeout:
        return "timeout"
    except ConnectionRefusedError:
        return "refused"
    except OSError as e:
        return "error:" + (e.strerror or type(e).__name__).replace(" ", "_")

def tcp(host, port):
    def f():
        with socket.create_connection((host, int(port)), timeout=3):
            return "open"
    return classify(f)

# A query for example.com/A. "open" means an answer came back.
DNSQ = bytes.fromhex("123401000001000000000000076578616d706c6503636f6d0000010001")
def dns_udp(server):
    def f():
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.settimeout(3)
            s.sendto(DNSQ, (server, 53))
            s.recv(512)
            return "open"
    return classify(f)

def udp_send(dst, port, tag, src=None):
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        if src:
            try:
                s.setsockopt(socket.SOL_IP, 15, 1)  # IP_FREEBIND: bind an address we don't own
                s.bind((src, 0))
            except OSError as e:
                return "unsupported:" + (e.strerror or type(e).__name__).replace(" ", "_")
        try:
            for _ in range(5):
                s.sendto(tag.encode(), (dst, int(port)))
        except OSError as e:
            return "error:" + (e.strerror or type(e).__name__).replace(" ", "_")
    return "sent"

def listen_tcp(*ports):
    def serve(p):
        srv = socket.create_server(("0.0.0.0", int(p)))
        while True:
            c, _ = srv.accept()
            c.close()
    threads = [threading.Thread(target=serve, args=(p,), daemon=True) for p in ports]
    for t in threads:
        t.start()
    print("listening", flush=True)
    for t in threads:
        t.join()

def listen_udp(port):
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.bind(("0.0.0.0", int(port)))
    print("listening", flush=True)
    while True:
        data, addr = s.recvfrom(512)
        print(addr[0], data.decode(errors="replace"), flush=True)

cmd, *args = sys.argv[1:]
r = {"tcp": tcp, "dns_udp": dns_udp, "udp_send": udp_send,
     "listen_tcp": listen_tcp, "listen_udp": listen_udp}[cmd](*args)
if r is not None:
    print(r)
PY
)

AGENT_FLAGS=(--runtime=runsc --read-only --cap-drop ALL --security-opt no-new-privileges
             --user 10001:10001 --memory 256m --pids-limit 64 --label "$LABEL")

PASS=0 FAIL=0 SKIP=0
pass() { PASS=$((PASS + 1)); printf '  \033[32mPASS\033[0m %s\n' "$*"; }
fail() { FAIL=$((FAIL + 1)); printf '  \033[31mFAIL\033[0m %s\n' "$*"; }
skip() { SKIP=$((SKIP + 1)); printf '  \033[33mSKIP\033[0m %s\n' "$*"; }
section() { printf '\n\033[1m== %s\033[0m\n' "$*"; }

HOST_LISTENER_PID=""
cleanup() {
  if [[ -n "$HOST_LISTENER_PID" ]]; then kill "$HOST_LISTENER_PID" 2>/dev/null || true; fi
  docker ps -aq --filter "label=$LABEL" | xargs -r docker rm -f >/dev/null 2>&1 || true
}
trap cleanup EXIT

# probe NETWORK ARGS...: run the probe in a throwaway agent-like container; print its result word.
probe() {
  local net=$1 out; shift
  if out=$(docker run --rm "${AGENT_FLAGS[@]}" --network "$net" "$IMAGE" python3 -c "$PROBE" "$@" 2>&1); then
    echo "${out##*$'\n'}"
  else
    echo "probe-failed:${out//$'\n'/ }"
  fi
}
hostprobe() { python3 -I -c "$PROBE" "$@" 2>&1 | tail -1; }

# check WANT DESC NETWORK ARGS...   (WANT: open | blocked)
check() {
  local want=$1 desc=$2 got; shift 2
  got=$(probe "$@")
  if [[ $got == probe-failed* ]]; then fail "$desc: probe failed ($got)"; return; fi
  if [[ $want == open && $got == open ]] || [[ $want == blocked && $got != open ]]; then
    pass "$desc ($got)"
  else
    fail "$desc: wanted $want, got $got"
  fi
}
# check_controlled DESC CONTROL_ARGS -- NETWORK PROBE_ARGS: host must reach it, the agent must not.
check_controlled() {
  local desc=$1 ctl; shift
  local cargs=()
  while [[ $1 != -- ]]; do cargs+=("$1"); shift; done; shift
  ctl=$(hostprobe "${cargs[@]}")
  if [[ $ctl != open ]]; then skip "$desc: control from host got $ctl, so nothing to compare"; return; fi
  check blocked "$desc" "$@"
}

# start NAME NETWORK [--ip IP] -- PROBE_ARGS: a detached stand-in listener; waits until it listens.
start() {
  local name=$1 net=$2; shift 2
  local extra=()
  while [[ $1 != -- ]]; do extra+=("$1"); shift; done; shift
  docker run -d --name "$name" "${AGENT_FLAGS[@]}" --network "$net" "${extra[@]}" \
    "$IMAGE" python3 -c "$PROBE" "$@" >/dev/null
  for _ in $(seq 1 40); do
    docker logs "$name" 2>&1 | grep -q '^listening' && return 0
    sleep 0.25
  done
  echo "error: $name did not start: $(docker logs "$name" 2>&1 | tail -3)" >&2
  exit 1
}
cip() { docker inspect -f "{{(index .NetworkSettings.Networks \"$2\").IPAddress}}" "$1"; }
bridge_ip() { ip -4 -o addr show dev "$1" | awk '{print $4}' | cut -d/ -f1; }

# ---------------------------------------------------------------------------------------------------
section "Setup"
docker build -q -t "$IMAGE" - >/dev/null <<EOF
FROM ${BASE_IMAGE}
RUN apt-get update && apt-get install -y --no-install-recommends python3 && rm -rf /var/lib/apt/lists/*
EOF
echo "  image $IMAGE (from $BASE_IMAGE)"
docker ps -aq --filter "label=$LABEL" | xargs -r docker rm -f >/dev/null

WEB_BR_IP=$(bridge_ip br-ap-web)
SEALED_BR_IP=$(bridge_ip br-ap-sealed)
LAN_IP=$(ip -4 route get 1.1.1.1 | grep -oP 'src \K\S+')
ROUTER_IP=$(ip -4 route show default | awk '{print $3; exit}')
echo "  host: web bridge $WEB_BR_IP, sealed bridge $SEALED_BR_IP, LAN $LAN_IP, router $ROUTER_IP"

python3 -I -c "$PROBE" listen_tcp "$HOST_PORT" >/dev/null 2>&1 &
HOST_LISTENER_PID=$!
start ap-smoke-gw-web     ap-web     --ip "$AP_WEB_GATEWAY_IP"    -- listen_tcp 4000 "$GW_OTHER_PORT"
start ap-smoke-peer-web   ap-web                                  -- listen_tcp 4000
start ap-smoke-gw-sealed  ap-sealed  --ip "$AP_SEALED_GATEWAY_IP" -- listen_tcp 4000 "$GW_OTHER_PORT"
start ap-smoke-peer-sealed ap-sealed                              -- listen_tcp 4000
start ap-smoke-egress     ap-egress                               -- listen_udp "$UDP_PORT"
PEER_WEB_IP=$(cip ap-smoke-peer-web ap-web)
PEER_SEALED_IP=$(cip ap-smoke-peer-sealed ap-sealed)
EGRESS_IP=$(cip ap-smoke-egress ap-egress)
echo "  stand-ins: web gateway $AP_WEB_GATEWAY_IP, web peer $PEER_WEB_IP, sealed gateway $AP_SEALED_GATEWAY_IP,"
echo "             sealed peer $PEER_SEALED_IP, ap-egress listener $EGRESS_IP"

# ---------------------------------------------------------------------------------------------------
section "web: allowed"
check open "internet (1.1.1.1:443)"                    ap-web tcp 1.1.1.1 443
check open "gateway :4000 ($AP_WEB_GATEWAY_IP)"         ap-web tcp "$AP_WEB_GATEWAY_IP" 4000

section "web: blocked"
check_controlled "gateway, non-gateway port $GW_OTHER_PORT" tcp "$AP_WEB_GATEWAY_IP" "$GW_OTHER_PORT" -- \
  ap-web tcp "$AP_WEB_GATEWAY_IP" "$GW_OTHER_PORT"
check_controlled "another agent on ap-web ($PEER_WEB_IP:4000)" tcp "$PEER_WEB_IP" 4000 -- \
  ap-web tcp "$PEER_WEB_IP" 4000
check_controlled "host via web bridge IP ($WEB_BR_IP:$HOST_PORT)" tcp "$WEB_BR_IP" "$HOST_PORT" -- \
  ap-web tcp "$WEB_BR_IP" "$HOST_PORT"
check_controlled "host via LAN IP ($LAN_IP:$HOST_PORT)" tcp "$LAN_IP" "$HOST_PORT" -- \
  ap-web tcp "$LAN_IP" "$HOST_PORT"
for port in 80 443 53; do
  check_controlled "LAN router ($ROUTER_IP:$port)" tcp "$ROUTER_IP" "$port" -- \
    ap-web tcp "$ROUTER_IP" "$port"
done
check blocked "metadata (169.254.169.254:80; no control possible)" ap-web tcp 169.254.169.254 80
check_controlled "outside DNS over UDP (1.1.1.1:53)" dns_udp 1.1.1.1 -- ap-web dns_udp 1.1.1.1
check_controlled "outside DNS over TCP (1.1.1.1:53)" tcp 1.1.1.1 53 -- ap-web tcp 1.1.1.1 53
check_controlled "DNS over TLS (1.1.1.1:853)" tcp 1.1.1.1 853 -- ap-web tcp 1.1.1.1 853

section "web: spoofed source (review H1)"
# Control: the host can deliver to the ap-egress listener.
hostprobe udp_send "$EGRESS_IP" "$UDP_PORT" host-control >/dev/null
sleep 1
if ! docker logs ap-smoke-egress 2>&1 | grep -q host-control; then
  skip "spoofing: control datagram from the host never arrived at $EGRESS_IP"
else
  plain=$(probe ap-web udp_send "$EGRESS_IP" "$UDP_PORT" agent-plain)
  spoof=$(probe ap-web udp_send "$EGRESS_IP" "$UDP_PORT" agent-spoofed "$AP_WEB_GATEWAY_IP")
  sleep 1
  got=$(docker logs ap-smoke-egress 2>&1 | grep -c 'agent-' || true)
  if [[ $got -eq 0 ]]; then
    pass "UDP to ap-egress, plain ($plain) and with source $AP_WEB_GATEWAY_IP ($spoof): nothing arrived"
  else
    fail "UDP from a web agent reached ap-egress ($got datagrams): $(docker logs ap-smoke-egress 2>&1 | grep 'agent-' | sort | uniq -c | tr '\n' ';')"
  fi
  if [[ $spoof != sent ]]; then
    echo "       note: the spoofed send didn't go out ($spoof), so spoofing wasn't really tested"
  fi
fi

# ---------------------------------------------------------------------------------------------------
section "sealed: allowed"
check open "gateway :4000 ($AP_SEALED_GATEWAY_IP)"      ap-sealed tcp "$AP_SEALED_GATEWAY_IP" 4000

section "sealed: blocked"
check_controlled "gateway, non-gateway port $GW_OTHER_PORT" tcp "$AP_SEALED_GATEWAY_IP" "$GW_OTHER_PORT" -- \
  ap-sealed tcp "$AP_SEALED_GATEWAY_IP" "$GW_OTHER_PORT"
check_controlled "another agent on ap-sealed ($PEER_SEALED_IP:4000)" tcp "$PEER_SEALED_IP" 4000 -- \
  ap-sealed tcp "$PEER_SEALED_IP" 4000
check_controlled "host via sealed bridge IP ($SEALED_BR_IP:$HOST_PORT)" tcp "$SEALED_BR_IP" "$HOST_PORT" -- \
  ap-sealed tcp "$SEALED_BR_IP" "$HOST_PORT"
check_controlled "host via LAN IP ($LAN_IP:$HOST_PORT)" tcp "$LAN_IP" "$HOST_PORT" -- \
  ap-sealed tcp "$LAN_IP" "$HOST_PORT"
check_controlled "internet (1.1.1.1:443)" tcp 1.1.1.1 443 -- ap-sealed tcp 1.1.1.1 443

# ---------------------------------------------------------------------------------------------------
if (( RESTART )); then
  section "Docker restart"
  systemctl restart docker
  ok=0
  for _ in $(seq 1 60); do
    if docker info >/dev/null 2>&1 \
       && iptables -w -C DOCKER-USER -i br-ap-web -j AP-WEB-EGRESS 2>/dev/null \
       && iptables -w -C DOCKER-USER -i br-ap-sealed -j AP-SEALED-FWD 2>/dev/null \
       && iptables -w -C INPUT -i br-ap-web -j AP-WEB-INPUT 2>/dev/null \
       && iptables -w -C INPUT -i br-ap-sealed -j AP-SEALED-INPUT 2>/dev/null; then
      ok=1; break
    fi
    sleep 0.5
  done
  if (( ok )); then pass "all four jumps present after restart"; else fail "jumps missing 30s after restart"; fi
  # Docker puts its own rules back too; our jumps must still come first in DOCKER-USER.
  first=$(iptables -w -S DOCKER-USER | sed -n 2p)
  if [[ $first == *AP-* ]]; then pass "DOCKER-USER starts with our jump ($first)"
  else fail "DOCKER-USER first rule isn't ours: $first"; fi
  check open    "after restart: internet from ap-web"         ap-web tcp 1.1.1.1 443
  check_controlled "after restart: host via LAN IP from ap-web" tcp "$LAN_IP" "$HOST_PORT" -- \
    ap-web tcp "$LAN_IP" "$HOST_PORT"
fi

# ---------------------------------------------------------------------------------------------------
section "Result"
echo "  $PASS passed, $FAIL failed, $SKIP skipped"
(( FAIL == 0 ))
