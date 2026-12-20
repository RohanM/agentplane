#!/usr/bin/env bash
# Host smoke tests (ADR 0031): the checks that need root, Docker and gVisor, run against the live install.
# Run by the operator, as root, from a clone (install.sh doesn't copy tests/ to /opt/trellis):
#   sudo tests/smoke.sh [--keep-image] [test...]          default: every safe test (below)
#   sudo tests/smoke.sh scratch-agent [--profile P]      an opt-in test, named explicitly (also github)
#   sudo tests/smoke.sh --allow-kill-all kill-all        the emergency stop, for real
#   sudo tests/smoke.sh --list
# It tests what is installed (/opt/trellis, /etc/trellis, the running containers), not this clone.
#
# Safe tests (the default) read state and start throwaway containers of their own; they never stop,
# restart or exec into an existing agent, the gateway or the resolver:
#   host            runsc pinned and held, docker knows runsc, firewall unit and rules (each rule once),
#                   sudoers, installed units, infra units running, kill switch
#   hardening       every trellis container: runsc, read-only, cap-drop ALL, no-new-privileges,
#                   non-root, memory and pids limits, no docker.sock, secret mounts only in the gateway
#   secrets         secret files' modes; no gateway secret, other agent's token, or Claude token (ADR 0034)
#                   in any agent's environment or in the host directories it mounts
#   sandbox         a throwaway agent-like container: gVisor, uid, no capabilities, read-only rootfs
#   network-web     from tr-web: internet and gateway/resolver open; every host address, the LAN router,
#                   metadata, other agents, outside DNS and the gateway's other ports blocked; no spoofing
#   network-sealed  from tr-sealed: only the gateway's ports
#   dns-log         a lookup from tr-web reaches the resolver's query log, with the client's own IP
#   gateway-auth    :4000, :3000, :4100 and :4200 refuse a missing or wrong key (401); under the kill
#                   switch, nothing listens
# Opt-in tests (only when named; they change the live plane, but only in the way described):
#   scratch-agent   spawns smoke-<id> (--profile, default pi-sealed), checks its container, that its key
#                   gets past auth (403 for a model it may not use: no upstream call), destroys it, and
#                   that the key is then refused (401). Two gateway hot reloads; no restarts.
#   claude-live     spawns smoke-<id> on pi-claude, runs one one-word prompt, checks the gateway logged a 200
#                   on a claude-* model for it (the gateway added the token, ADR 0034), that its token is the
#                   image's placeholder, and that the DNS log shows no Anthropic lookup by it; destroys it.
#                   Uses the operator's subscription (one short call).
#   github          ADR 0032 step 4: trellis github-token, then spawns smoke-<id> (--profile, default
#                   pi-lead: a profile with a git grant on GITHUB_REPOS' first repo) and, inside it: git
#                   ls-remote and push --dry-run of that repo through the gateway, gh api on it, GraphQL
#                   refused (403), an unmapped repo refused (403), and its stand-in refused by api.github.com
#                   itself (401); that it holds no GitHub token; destroys it. Writes nothing to GitHub.
#   gateway-swap    trellis up gateway with the gateway running (ADR 0027, F6): the gateway restarts
#                   (calls in flight fail), the agents keep running
#   firewall-reload systemctl reload trellis-firewall: rules re-applied once each, agents keep running
#   kill-all        needs --allow-kill-all as well. trellis kill-all with the live agents (ADR 0023): every
#                   agent and the gateway are SIGKILLed; checks; the gateway started under deny-all; then
#                   trellis resume, and trellis recreate of each agent that was running before (unless
#                   --no-recreate)
#
# Side effects of the safe tests: containers named tr-smoke-<run>-* (label trellis.smoke=<run>, no
# trellis=1, so trellis doesn't list them), removed on exit; a probe image trellis/smoketest:<hash>
# (BASE_IMAGE + python3), built if missing and removed on exit unless it existed or --keep-image; a TCP
# listener on the host's own IPv4 addresses on a free port, for the length of the network tests; and one
# lookup of trellis-smoke-<run>.example.com in the DNS log.
#
# Secrets: never printed. Values are compared in memory or through a root-only pattern file (grep -f),
# never put in a command line; tokens reach probe containers by name (-e NAME). Only the names of what
# matched are printed. A "blocked" check passes on anything but a completed connection, and only after a
# control from the host reached the same target (otherwise SKIP: a blocked result would prove nothing).
#
# TODO: not yet run on a host (written 2026-12-14 off-host, shellcheck only). The first run verifies the
# script itself; see ADR 0031 for what each assumption needs.
set -euo pipefail

TR_OPT=/opt/trellis
TR_HOME=/var/lib/trellis
TR_ETC=/etc/trellis
SECRETS=$TR_ETC/secrets
AGENTS_DIR=$TR_HOME/agents
GW_DIR=$TR_HOME/gateway
DNS_LOG=/var/log/trellis/dns
KILL_MARKER=$TR_HOME/killed
TRELLIS=/usr/local/sbin/trellis
FIREWALL=$TR_OPT/host/firewall/web-firewall.sh
REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

SAFE_TESTS=(host hardening secrets sandbox network-web network-sealed dns-log gateway-auth)
OPT_TESTS=(scratch-agent claude-live github gateway-swap firewall-reload kill-all)

usage() { sed -n '2,7p' "$0"; }
die() { echo "smoke: error: $*" >&2; exit 1; }

KEEP_IMAGE=0 ALLOW_KILL_ALL=0 RECREATE=1 SCRATCH_PROFILE=
tests=() ARGS=("$@")
while [[ $# -gt 0 ]]; do
  case "$1" in
    --keep-image) KEEP_IMAGE=1 ;;
    --allow-kill-all) ALLOW_KILL_ALL=1 ;;
    --no-recreate) RECREATE=0 ;;
    --profile) [[ $# -ge 2 && "$2" =~ ^[a-z][a-z0-9-]{0,30}$ ]] || die "--profile needs a profile name"
               SCRATCH_PROFILE=$2; shift ;;
    --list) printf 'safe (default): %s\nopt-in:         %s\n' "${SAFE_TESTS[*]}" "${OPT_TESTS[*]}"; exit 0 ;;
    -h|--help) usage; exit 0 ;;
    -*) die "unknown option: $1" ;;
    *) [[ " ${SAFE_TESTS[*]} ${OPT_TESTS[*]} " == *" $1 "* ]] || die "unknown test: $1 (--list)"
       tests+=("$1") ;;
  esac
  shift
done
(( ${#tests[@]} )) || tests=("${SAFE_TESTS[@]}")
if [[ " ${tests[*]} " == *" kill-all "* ]] && (( ! ALLOW_KILL_ALL )); then
  die "kill-all stops every agent and the gateway: pass --allow-kill-all as well to run it"
fi

# ---------------------------------------------------------------- preflight
[[ $EUID -eq 0 ]] || die "run as root: sudo $0 ${ARGS[*]}"
for t in docker python3 iptables ip systemctl apt-mark dpkg-query visudo rsync sudo grep od; do
  command -v "$t" >/dev/null || die "$t is missing"
done
[[ -r $TR_OPT/versions.env && -r $TR_ETC/site.env && -x $TRELLIS ]] \
  || die "no trellis install here (run install.sh first)"
# shellcheck source=SCRIPTDIR/../versions.env
source "$TR_OPT/versions.env"
# shellcheck disable=SC1091
source "$TR_ETC/site.env"
[[ -n "${BASE_IMAGE:-}" && -n "${GVISOR_VERSION:-}" && -n "${TR_WEB_GATEWAY_IP:-}" && -n "${TR_WEB_RESOLVER_IP:-}" \
   && -n "${TR_SEALED_GATEWAY_IP:-}" ]] || die "versions.env or site.env is missing values"

RUNID=$(od -An -N4 -tx1 /dev/urandom | tr -d ' \n')
LABEL=trellis.smoke=$RUNID
TMPD=$(mktemp -d)            # 0700, root's: pattern files and resolv.conf copies
chmod 0711 "$TMPD"           # docker bind-mounts the resolv.conf files below from here

PASS=0 FAIL=0 SKIP=0
pass()    { PASS=$((PASS + 1)); printf '  \033[32mPASS\033[0m %s\n' "$*"; }
fail()    { FAIL=$((FAIL + 1)); printf '  \033[31mFAIL\033[0m %s\n' "$*"; }
skip()    { SKIP=$((SKIP + 1)); printf '  \033[33mSKIP\033[0m %s\n' "$*"; }
note()    { printf '       %s\n' "$*"; }
section() { printf '\n\033[1m== %s\033[0m\n' "$*"; }
# printable STRING: strip control characters from text that may come from an agent (file or env names).
printable() { LC_ALL=C tr -cd '[:print:]' <<<"$1"; }

# trellis as trellis, from / (the clone may sit where trellis can't read). Root needs no password.
# shellcheck disable=SC2032,SC2033  # in -u trellis, trellis is the user, not this function
trellis() { (cd / && sudo -n -u trellis "$TRELLIS" "$@"); }
killed() { [[ -e $KILL_MARKER ]]; }
running() { [[ "$(docker inspect -f '{{.State.Running}}' "$1" 2>/dev/null)" == true ]]; }

# ---------------------------------------------------------------- cleanup (only what this run created)
HOST_LISTENER_PID="" BUILT_IMAGE="" SCRATCH="" KILL_TEST_ACTIVE=0
cleanup() {
  local rc=$?
  [[ -z "$HOST_LISTENER_PID" ]] || kill "$HOST_LISTENER_PID" 2>/dev/null || true
  docker ps -aq --filter "label=$LABEL" | xargs -r docker rm -f >/dev/null 2>&1 || true
  if [[ -n "$SCRATCH" && -e $AGENTS_DIR/$SCRATCH ]]; then
    echo "smoke: destroying the scratch agent $SCRATCH" >&2
    trellis destroy "$SCRATCH" >&2 || echo "smoke: destroy failed: run trellis destroy $SCRATCH" >&2
  fi
  if [[ -n "$BUILT_IMAGE" ]] && (( ! KEEP_IMAGE )); then docker rmi "$BUILT_IMAGE" >/dev/null 2>&1 || true; fi
  if (( KILL_TEST_ACTIVE )) && killed; then
    echo "smoke: the kill-all test stopped part-way and the kill switch is still set. Look at the output" \
         "above, then: sudo -u trellis trellis resume, and trellis recreate each agent." >&2
  fi
  rm -rf "$TMPD"
  exit "$rc"
}
trap cleanup EXIT
trap 'exit 130' INT TERM

# ---------------------------------------------------------------- the probe
# One program, run in throwaway containers and on the host. Prints one word (or key=value line).
PROBE=$(cat <<'PY'
import os, socket, subprocess, sys, threading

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

def dns_query(name):
    q = bytes.fromhex("123401000001000000000000")
    for label in name.split("."):
        q += bytes([len(label)]) + label.encode()
    return q + bytes.fromhex("0000010001")

def dns_udp(server, name="example.com"):
    def f():
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.settimeout(3)
            s.connect((server, 53))
            src = s.getsockname()[0]
            s.send(dns_query(name))
            s.recv(512)
            return "open src=" + src
    return classify(f)

# http_req METHOD HOST PORT PATH [NAME=ENV ...]: the status code. Header values (and BODY) come from the
# environment, so tokens never appear in an argv.
def http_req(method, host, port, path, *hdrs, cafile=None):
    import http.client
    def f():
        headers, body = {}, None
        for h in hdrs:
            k, _, env = h.partition("=")
            if k == "BODY":
                body = os.environ[env]
            else:
                headers[k] = os.environ[env]
        c = http.client.HTTPConnection(host, int(port), timeout=10)
        if cafile:   # TLS to the gateway, by the name its certificate has (ADR 0032 step 4)
            import ssl
            ctx = ssl.create_default_context(cafile=cafile)
            c.sock = ctx.wrap_socket(socket.create_connection((host, int(port)), timeout=10), server_hostname="gateway")
            headers.setdefault("host", f"gateway:{port}")
        c.request(method, path, body=body, headers=headers)
        return str(c.getresponse().status)
    return classify(f)

# https_req METHOD HOST PORT PATH CAFILE [NAME=ENV ...]: http_req over TLS, trusting CAFILE alone.
def https_req(method, host, port, path, cafile, *hdrs):
    return http_req(method, host, port, path, *hdrs, cafile=cafile)

def sandbox():
    st = dict(l.split(":", 1) for l in open("/proc/self/status").read().splitlines() if ":" in l)
    capeff = int(st.get("CapEff", "ffff").strip(), 16)
    nnp = st.get("NoNewPrivs", "?").strip()
    # The root mount's options (a write test proves nothing as uid 10001: / is root's anyway).
    rootfs = "?"
    for line in open("/proc/self/mounts").read().splitlines():
        f = line.split()
        if len(f) > 3 and f[1] == "/":
            rootfs = "ro" if "ro" in f[3].split(",") else "rw"
    gv = "unknown"
    try:
        out = subprocess.run(["dmesg"], capture_output=True, text=True, timeout=5).stdout
        gv = "yes" if "gVisor" in out else "no"
    except Exception:
        pass
    return f"uid={os.getuid()} capeff={capeff} nnp={nnp} rootfs={rootfs} gvisor={gv}"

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

# listen_tcp PORT [ADDR...]: accept and close. Port 0: the first address picks a free port, the rest share it.
def listen_tcp(port, *addrs):
    port, socks = int(port), []
    for a in (addrs or ("0.0.0.0",)):
        s = socket.create_server((a, port))
        port = s.getsockname()[1]
        socks.append(s)
    def serve(srv):
        while True:
            c, _ = srv.accept()
            c.close()
    for s in socks:
        threading.Thread(target=serve, args=(s,), daemon=True).start()
    print("listening", port, flush=True)
    threading.Event().wait()

def listen_udp(port):
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.bind(("0.0.0.0", int(port)))
    print("listening", flush=True)
    while True:
        data, addr = s.recvfrom(512)
        print(addr[0], data.decode(errors="replace"), flush=True)

cmd, *args = sys.argv[1:]
r = {"tcp": tcp, "dns_udp": dns_udp, "http_req": http_req, "https_req": https_req, "sandbox": sandbox, "udp_send": udp_send,
     "listen_tcp": listen_tcp, "listen_udp": listen_udp}[cmd](*args)
if r is not None:
    print(r)
PY
)

# Built (or found) once, in the main shell, before the tests that use it: probes run in subshells.
IMAGE=""
probe_image() {
  [[ -z "$IMAGE" ]] || return 0
  local df
  df="FROM ${BASE_IMAGE}
RUN apt-get update && apt-get install -y --no-install-recommends python3 && rm -rf /var/lib/apt/lists/*
LABEL trellis.smoke-image=1"
  IMAGE=trellis/smoketest:$(printf '%s' "$df" | sha256sum | cut -c1-12)
  if ! docker image inspect "$IMAGE" >/dev/null 2>&1; then
    echo "  building the probe image $IMAGE (from BASE_IMAGE + python3)"
    docker build -q -t "$IMAGE" - <<<"$df" >/dev/null || die "building $IMAGE failed"
    BUILT_IMAGE=$IMAGE
  fi
}

# The hardening of an agent container (bin/trellis's BASE_FLAGS and limits), on every probe container.
PROBE_FLAGS=(--runtime=runsc --read-only --cap-drop ALL --security-opt no-new-privileges --tmpfs /tmp
             --user 10001:10001 --memory 128m --memory-swap 128m --pids-limit 64 --label "$LABEL")
# Agents don't use Docker's DNS (it doesn't work under runsc): they get their own resolv.conf, as here.
printf 'nameserver %s\noptions ndots:0 timeout:2 attempts:2\n' "$TR_WEB_RESOLVER_IP" >"$TMPD/resolv.web"
printf 'nameserver 127.0.0.1\noptions timeout:1 attempts:1\n' >"$TMPD/resolv.sealed"
chmod 0644 "$TMPD"/resolv.*
net_flags() {
  case "$1" in
    tr-web)    printf '%s\n' --network tr-web -v "$TMPD/resolv.web:/etc/resolv.conf:ro" ;;
    tr-sealed) printf '%s\n' --network tr-sealed -v "$TMPD/resolv.sealed:/etc/resolv.conf:ro" ;;
    *)         printf '%s\n' --network "$1" ;;
  esac
}

# probe NETWORK [-e NAME ...] -- ARGS: run the probe in a throwaway agent-like container; print its last line.
# probe usually runs in a command substitution (a subshell), so N alone wouldn't make names unique.
N=0
probe() {
  local net=$1 out extra=() nf; shift
  while [[ $1 != -- ]]; do extra+=("$1"); shift; done; shift
  probe_image
  mapfile -t nf < <(net_flags "$net")
  N=$((N + 1))
  if out=$(docker run --rm --name "tr-smoke-$RUNID-$BASHPID-$N" "${PROBE_FLAGS[@]}" "${nf[@]}" "${extra[@]}" \
             "$IMAGE" python3 -c "$PROBE" "$@" 2>&1); then
    echo "${out##*$'\n'}"
  else
    echo "probe-failed:$(printable "${out//$'\n'/ }")"
  fi
}
hostprobe() { python3 -I -c "$PROBE" "$@" 2>&1 | tail -1 || true; }

# check WANT DESC NETWORK ARGS...   (WANT: open | blocked)
check() {
  local want=$1 desc=$2 got; shift 2
  got=$(probe "$1" -- "${@:2}")
  if [[ $got == probe-failed* ]]; then fail "$desc: probe failed ($got)"; return; fi
  if [[ $want == open && $got == open* ]] || [[ $want == blocked && $got != open* ]]; then
    pass "$desc ($got)"
  else
    fail "$desc: wanted $want, got $got"
  fi
}
# check_controlled DESC CONTROL_ARGS -- NETWORK PROBE_ARGS: the host reaches it, the agent must not.
check_controlled() {
  local desc=$1 ctl; shift
  local cargs=()
  while [[ $1 != -- ]]; do cargs+=("$1"); shift; done; shift
  ctl=$(hostprobe "${cargs[@]}")
  if [[ $ctl != open* ]]; then skip "$desc: control from the host got $ctl, so nothing to compare"; return; fi
  check blocked "$desc" "$@"
}

# start NAME NETWORK -- PROBE_ARGS: a detached listener of this run; waits until it listens.
start() {
  local name=tr-smoke-$RUNID-$1 net=$2 nf; shift 3
  probe_image
  mapfile -t nf < <(net_flags "$net")
  docker run -d --name "$name" "${PROBE_FLAGS[@]}" "${nf[@]}" "$IMAGE" python3 -c "$PROBE" "$@" >/dev/null
  for _ in $(seq 1 40); do
    docker logs "$name" 2>&1 | grep -c '^listening' >/dev/null && return 0
    sleep 0.25
  done
  die "$name didn't start: $(printable "$(docker logs "$name" 2>&1 | tail -3)")"
}
cip() { docker inspect -f "{{(index .NetworkSettings.Networks \"$2\").IPAddress}}" "$1"; }

# A TCP listener on every IPv4 address of the host but loopback, on a free port (HOST_PORT).
HOST_PORT="" HOST_IPS=()
host_listener() {
  [[ -z "$HOST_LISTENER_PID" ]] || return 0
  mapfile -t HOST_IPS < <(ip -4 -o addr show scope global | awk '{print $4}' | cut -d/ -f1 | sort -u)
  (( ${#HOST_IPS[@]} )) || die "the host has no global IPv4 address"
  local out=$TMPD/listener.out i
  python3 -I -c "$PROBE" listen_tcp 0 "${HOST_IPS[@]}" >"$out" 2>&1 &
  HOST_LISTENER_PID=$!
  for i in $(seq 1 40); do
    HOST_PORT=$(awk '/^listening/{print $2}' "$out")
    [[ -z "$HOST_PORT" ]] || break
    sleep 0.25
  done
  [[ -n "$HOST_PORT" ]] || die "the host listener didn't start: $(head -3 "$out")"
}

# Agent containers that run now, and when each started: "name started" lines (to show none restarted).
agent_starts() {
  docker ps -q --filter label=trellis.role=agent \
    | xargs -r docker inspect -f '{{.Name}} {{.State.StartedAt}}' 2>/dev/null | sed 's#^/##' | sort || true
}
same_agents() {   # same_agents BEFORE WHAT [AGENT]: AGENT (the scratch agent) left out of the comparison
  local after; after=$(agent_starts)
  [[ -z "${3:-}" ]] || after=$(grep -vE "^(pi|zc)-$3 " <<<"$after" || true)
  if [[ "$1" == "$after" ]]; then
    pass "$2: every agent container kept running ($(grep -c . <<<"$1" || true) running)"
  else
    fail "$2: agent containers changed: before [$(tr '\n' ' ' <<<"$1")] after [$(tr '\n' ' ' <<<"$after")]"
  fi
}

# Our chains have each rule once, and each jump to them is there exactly once.
firewall_rules_once() {
  local ch dups spec parent br chain n bad=0
  for ch in TR-WEB-EGRESS TR-WEB-INPUT TR-SEALED-FWD TR-SEALED-INPUT; do
    if ! iptables -w -S "$ch" >/dev/null 2>&1; then fail "chain $ch is missing"; bad=1; continue; fi
    dups=$(iptables -w -S "$ch" | sort | uniq -d)
    if [[ -n "$dups" ]]; then fail "$ch has duplicate rules: $dups"; bad=1; fi
  done
  for spec in DOCKER-USER:br-tr-web:TR-WEB-EGRESS INPUT:br-tr-web:TR-WEB-INPUT \
              DOCKER-USER:br-tr-sealed:TR-SEALED-FWD INPUT:br-tr-sealed:TR-SEALED-INPUT; do
    IFS=: read -r parent br chain <<<"$spec"
    n=$(iptables -w -S "$parent" 2>/dev/null | grep -c -- "-i $br .*-j $chain\$" || true)
    if [[ $n != 1 ]]; then fail "$parent has $n jumps from $br to $chain (want 1)"; bad=1; fi
  done
  (( bad )) || pass "firewall: each rule and each jump once"
}

# ================================================================= tests
t_host() {
  section "host"
  local have
  have=$(dpkg-query -W -f '${Version}' runsc 2>/dev/null || true)
  if [[ "$have" == "$GVISOR_VERSION" ]]; then pass "runsc $have (the pin)"; else fail "runsc ${have:-missing}, pinned $GVISOR_VERSION"; fi
  if apt-mark showhold 2>/dev/null | grep -cx runsc >/dev/null; then pass "runsc held"; else fail "runsc isn't held (apt-mark hold runsc)"; fi
  if docker info --format '{{json .Runtimes}}' 2>/dev/null | grep -c '"runsc"' >/dev/null; then pass "docker has the runsc runtime"
  else fail "docker doesn't list the runsc runtime"; fi
  if systemctl is-active --quiet trellis-firewall; then pass "trellis-firewall active"; else fail "trellis-firewall isn't active"; fi
  if "$FIREWALL" --check >/dev/null 2>&1; then pass "firewall rules as last applied (web-firewall.sh --check)"
  else fail "web-firewall.sh --check failed: the rules changed since the last apply"; fi
  firewall_rules_once
  local first; first=$(iptables -w -S DOCKER-USER 2>/dev/null | sed -n 2p || true)
  if [[ $first == *"-j TR-"* ]]; then pass "DOCKER-USER starts with our jump"; else fail "DOCKER-USER's first rule isn't ours: $first"; fi
  if visudo -cf /etc/sudoers.d/trellis >/dev/null 2>&1; then pass "sudoers drop-in valid"; else fail "/etc/sudoers.d/trellis missing or invalid"; fi
  local u bad=()
  for u in "$TR_OPT"/host/systemd/*; do
    cmp -s "$u" "/etc/systemd/system/$(basename "$u")" || bad+=("$(basename "$u")")
  done
  if (( ${#bad[@]} == 0 )); then pass "systemd units match /opt/trellis"; else fail "units differ from /opt/trellis: ${bad[*]} (rerun install.sh)"; fi
  if [[ -e $TR_OPT/tests || -e $TR_OPT/.claude ]]; then
    fail "/opt/trellis has tests/ or .claude/ (install.sh now removes them: rerun it)"
  else
    pass "/opt/trellis has no tests/ or .claude/"
  fi
  # What the clone would change in /opt (contents only): a note, since this tests what is installed.
  local diff
  diff=$(rsync -rnc --delete --out-format='%n' --exclude .git --exclude site --exclude /tmp --exclude __pycache__ \
           --exclude /tests --exclude /.claude "$REPO_DIR/" "$TR_OPT/" 2>/dev/null | grep -v '/$' || true)
  [[ -z "$diff" ]] || note "this clone differs from /opt/trellis in $(grep -c . <<<"$diff") file(s): the tests check what is installed"
  if killed; then
    skip "kill switch is set (since $(sed -n 's/^killed_at=//p' "$KILL_MARKER" | head -1)): gateway and agents expected down"
    return
  fi
  pass "kill switch not set"
  for u in gateway resolver; do
    if systemctl is-active --quiet "trellis-$u"; then pass "trellis-$u active"; else fail "trellis-$u isn't active"; fi
  done
  local t name prof unit
  for t in "$AGENTS_DIR"/*/token; do
    [[ -e "$t" ]] || continue
    name=$(basename "$(dirname "$t")")
    prof=$(cat "$AGENTS_DIR/$name/profile" 2>/dev/null || true)
    if docker container inspect "pi-$name" >/dev/null 2>&1; then unit=trellis-pi@$name; else unit=trellis-agent@$name; fi
    if systemctl is-active --quiet "$unit"; then pass "$unit active (profile ${prof:-?})"
    else note "$unit isn't active (profile ${prof:-?}): stopped on purpose? (trellis recreate $name)"; fi
  done
}

# check_container C: the hardening trellis gives every container it creates.
check_container() {
  local c=$1 f
  f=$(docker inspect -f '{{.HostConfig.Runtime}}|{{.HostConfig.ReadonlyRootfs}}|{{json .HostConfig.CapDrop}}|{{json .HostConfig.CapAdd}}|{{json .HostConfig.SecurityOpt}}|{{.Config.User}}|{{.HostConfig.Memory}}|{{.HostConfig.PidsLimit}}|{{.HostConfig.Privileged}}|{{.HostConfig.NetworkMode}}|{{index .Config.Labels "trellis.role"}}' "$c" 2>/dev/null) \
    || { fail "$c: can't inspect"; return; }
  local rt ro drop add sec user mem pids priv netmode role problems=()
  IFS='|' read -r rt ro drop add sec user mem pids priv netmode role <<<"$f"
  [[ $rt == runsc ]] || problems+=("runtime $rt")
  [[ $ro == true ]] || problems+=("rootfs writable")
  [[ $drop == *'"ALL"'* ]] || problems+=("cap-drop $drop")
  [[ $add == null || $add == '[]' ]] || problems+=("cap-add $add")
  [[ $sec == *no-new-privileges* ]] || problems+=("no no-new-privileges")
  [[ -n $user && ${user%%:*} != 0 && ${user%%:*} != root ]] || problems+=("user '${user}'")
  [[ $mem =~ ^[1-9][0-9]*$ ]] || problems+=("no memory limit")
  [[ $pids =~ ^[1-9][0-9]*$ ]] || problems+=("no pids limit")
  [[ $priv == false ]] || problems+=("privileged")
  [[ $netmode != host && $netmode != container:* ]] || problems+=("network $netmode")
  local src
  while IFS= read -r src; do
    [[ -n $src ]] || continue
    case "$src" in
      *docker.sock*) problems+=("mounts $(printable "$src")") ;;
      "$SECRETS"/*)
        [[ $c == tr-gateway && ( $src == "$SECRETS/opencode_go_api_key" || $src == "$SECRETS/claude/operator.oauth_token" ) ]] \
          || problems+=("mounts secret $src") ;;
    esac
  done < <(docker inspect -f '{{range .Mounts}}{{println .Source}}{{end}}' "$c")
  if (( ${#problems[@]} )); then fail "$c (${role:-?}): ${problems[*]}"
  else pass "$c (${role:-?}): runsc, read-only, cap-drop ALL, no-new-privileges, user $user, mem $mem, pids $pids, no docker.sock"; fi
}

t_hardening() {
  section "hardening (every trellis container)"
  local cs c
  mapfile -t cs < <(docker ps -a --filter label=trellis=1 --format '{{.Names}}' | sort)
  (( ${#cs[@]} )) || { skip "no trellis containers"; return; }
  for c in "${cs[@]}"; do check_container "$c"; done
  # Also any container on the agent networks that trellis didn't make (not this run's).
  local net others
  for net in tr-web tr-sealed tr-mcp tr-egress; do
    others=$(docker network inspect "$net" -f '{{range .Containers}}{{println .Name}}{{end}}' 2>/dev/null \
             | grep -v -e '^$' -e "^tr-smoke-$RUNID-" | while read -r c; do
                 [[ "$(docker inspect -f '{{index .Config.Labels "trellis"}}' "$c" 2>/dev/null)" == 1 ]] || echo "$c"
               done || true)
    if [[ -n $others ]]; then fail "$net has containers trellis didn't create: $(tr '\n' ' ' <<<"$others")"
    else pass "$net: only trellis containers"; fi
  done
}

# secret_values: "label<TAB>value" lines, for in-memory comparison only. Never printed.
secret_values() {
  local f n
  for f in opencode_go_api_key telegram_bot_token; do
    [[ -s $SECRETS/$f ]] && printf '%s\t%s\n' "$f" "$(<"$SECRETS/$f")"
  done
  [[ -s $SECRETS/claude/operator.oauth_token ]] && printf 'claude\t%s\n' "$(<"$SECRETS/claude/operator.oauth_token")"
  [[ -s $GW_DIR/session_key ]] && printf 'session_key\t%s\n' "$(<"$GW_DIR/session_key")"
  for f in "$AGENTS_DIR"/*/token; do
    [[ -s $f ]] || continue
    n=$(basename "$(dirname "$f")")
    printf 'token:%s\t%s\n' "$n" "$(<"$f")"
  done
  return 0
}

t_secrets() {
  section "secrets"
  local bad
  bad=$(find "$SECRETS" -perm /o=rwx -printf '%P\n' 2>/dev/null || echo "(can't read $SECRETS)")
  if [[ -z $bad ]]; then pass "nothing in $SECRETS is world-accessible"; else fail "world-accessible in $SECRETS: $bad"; fi
  local mode; mode=$(stat -c '%U:%G:%a' "$SECRETS")
  if [[ $mode == root:trellis:750 ]]; then pass "$SECRETS root:trellis 0750"
  else fail "$SECRETS is $mode, want root:trellis:750"; fi
  local labels=() values=() l v
  while IFS=$'\t' read -r l v; do [[ -n $v ]] && { labels+=("$l"); values+=("$v"); }; done < <(secret_values)
  (( ${#values[@]} )) || { skip "no secret values found to look for"; return; }
  local cs c name envs found i e mounts src pat hits
  mapfile -t cs < <(docker ps -a --filter label=trellis.role=agent --format '{{.Names}}' | sort)
  (( ${#cs[@]} )) || { skip "no agent containers"; return; }
  for c in "${cs[@]}"; do
    name=${c#*-}
    envs=$(docker inspect -f '{{range .Config.Env}}{{println .}}{{end}}' "$c" 2>/dev/null) || { skip "$c: gone"; continue; }
    found=()
    for i in "${!values[@]}"; do
      [[ ${labels[i]} == "token:$name" ]] && continue                 # its own gateway key
      [[ $envs == *"${values[i]}"* ]] && found+=("${labels[i]}")
    done
    while IFS= read -r e; do
      case "${e%%=*}" in TELEGRAM_BOT_TOKEN|SESSION_KEY|*OPENCODE*|*API_KEY*) found+=("env:$(printable "${e%%=*}")") ;; esac
    done <<<"$envs"
    if (( ${#found[@]} )); then fail "$c: environment holds: ${found[*]}"; else pass "$c: environment holds no secret but its own"; fi
    # The host directories it mounts (workspace, state, rendered config). grep -r doesn't follow the
    # agent's symlinks; the patterns come from a root-only file, never argv.
    pat=$TMPD/pat-$name
    : >"$pat"; chmod 0600 "$pat"
    for i in "${!values[@]}"; do
      [[ ${labels[i]} == "token:$name" ]] && continue
      printf '%s\n' "${values[i]}" >>"$pat"
    done
    hits=()
    mapfile -t mounts < <(docker inspect -f '{{range .Mounts}}{{if eq .Type "bind"}}{{println .Source}}{{end}}{{end}}' "$c")
    for src in "${mounts[@]}"; do
      [[ -n $src && -s $pat ]] || continue
      if grep -rqsF -f "$pat" -- "$src"; then hits+=("$src"); fi
    done
    rm -f "$pat"
    if (( ${#hits[@]} )); then fail "$c: a secret value (not its own) is in: ${hits[*]} (find it as root: grep -rlF -f <pattern file>)"
    else pass "$c: no other secret in its ${#mounts[@]} mounted host paths"; fi
  done
}

t_sandbox() {
  section "sandbox (a throwaway container with the agents' flags)"
  local out
  out=$(probe tr-web -- sandbox)
  [[ $out != probe-failed* ]] || { fail "probe container failed: $out"; return; }
  note "$out"
  if [[ $out == *"uid=10001 "* ]]; then pass "runs as uid 10001"; else fail "uid: $out"; fi
  if [[ $out == *" capeff=0 "* ]]; then pass "no effective capabilities"; else fail "capabilities: $out"; fi
  case "$out" in
    *" rootfs=ro "*) pass "root filesystem mounted read-only" ;;
    *" rootfs=? "*) skip "rootfs: no / in /proc/self/mounts; hardening checks docker's ReadonlyRootfs" ;;
    *) fail "rootfs: $out" ;;
  esac
  case "$out" in
    *" nnp=1 "*) pass "no_new_privs set" ;;
    *" nnp=? "*) skip "no_new_privs: /proc/self/status doesn't show it under gVisor" ;;
    *) fail "no_new_privs: $out" ;;
  esac
  case "$out" in
    *gvisor=yes*) pass "runs under gVisor (dmesg)" ;;
    *) skip "gVisor not confirmed from inside (dmesg: ${out##*gvisor=}); hardening checks docker's runtime" ;;
  esac
}

t_network_web() {
  section "network-web: allowed"
  host_listener
  if killed; then skip "kill switch set: the gateway is down"; else
    check open "gateway :4000 ($TR_WEB_GATEWAY_IP)" tr-web tcp "$TR_WEB_GATEWAY_IP" 4000
  fi
  check open "internet (1.1.1.1:443)" tr-web tcp 1.1.1.1 443
  check open "resolver ($TR_WEB_RESOLVER_IP:53/udp)" tr-web dns_udp "$TR_WEB_RESOLVER_IP"
  section "network-web: blocked"
  local p ip router
  for p in 4101 15000 15020 15021; do   # 4101: trellis notify (ADR 0029)
    check_controlled "gateway, non-route port $p" tcp "$TR_WEB_GATEWAY_IP" "$p" -- tr-web tcp "$TR_WEB_GATEWAY_IP" "$p"
  done
  start peer-web tr-web -- listen_tcp 4000
  local peer; peer=$(cip "tr-smoke-$RUNID-peer-web" tr-web)
  check_controlled "another container on tr-web ($peer:4000)" tcp "$peer" 4000 -- tr-web tcp "$peer" 4000
  for ip in "${HOST_IPS[@]}"; do
    check_controlled "host address $ip:$HOST_PORT" tcp "$ip" "$HOST_PORT" -- tr-web tcp "$ip" "$HOST_PORT"
  done
  router=$(ip -4 route show default | awk '{print $3; exit}')
  if [[ -n $router ]]; then
    for p in 80 443 53; do
      check_controlled "LAN router ($router:$p)" tcp "$router" "$p" -- tr-web tcp "$router" "$p"
    done
  else
    skip "no default route: no LAN router to test"
  fi
  check blocked "metadata (169.254.169.254:80; no control possible)" tr-web tcp 169.254.169.254 80
  check_controlled "outside DNS over UDP (1.1.1.1:53)" dns_udp 1.1.1.1 -- tr-web dns_udp 1.1.1.1
  check_controlled "outside DNS over TCP (1.1.1.1:53)" tcp 1.1.1.1 53 -- tr-web tcp 1.1.1.1 53
  check_controlled "DNS over TLS (1.1.1.1:853)" tcp 1.1.1.1 853 -- tr-web tcp 1.1.1.1 853

  section "network-web: spoofed source (review H1)"
  start egress tr-egress -- listen_udp 47003
  local eip plain spoof got
  eip=$(cip "tr-smoke-$RUNID-egress" tr-egress)
  hostprobe udp_send "$eip" 47003 host-control >/dev/null
  sleep 1
  if ! docker logs "tr-smoke-$RUNID-egress" 2>&1 | grep -c host-control >/dev/null; then
    skip "spoofing: the control datagram from the host never arrived at $eip"
    return
  fi
  plain=$(probe tr-web -- udp_send "$eip" 47003 agent-plain)
  spoof=$(probe tr-web -- udp_send "$eip" 47003 agent-spoofed "$TR_WEB_GATEWAY_IP")
  sleep 1
  got=$(docker logs "tr-smoke-$RUNID-egress" 2>&1 | grep -c 'agent-' || true)
  if [[ $got -eq 0 ]]; then
    pass "UDP to tr-egress, plain ($plain) and from $TR_WEB_GATEWAY_IP ($spoof): nothing arrived"
  else
    fail "UDP from tr-web reached tr-egress ($got datagrams)"
  fi
  [[ $spoof == sent ]] || note "the spoofed send didn't go out ($spoof), so spoofing wasn't really tested"
}

t_network_sealed() {
  section "network-sealed: allowed"
  host_listener
  if killed; then skip "kill switch set: the gateway is down"; else
    check open "gateway :4000 ($TR_SEALED_GATEWAY_IP)" tr-sealed tcp "$TR_SEALED_GATEWAY_IP" 4000
  fi
  section "network-sealed: blocked"
  local p ip
  for p in 4101 15000 15020 15021; do   # 4101: trellis notify (ADR 0029)
    check_controlled "gateway, non-route port $p" tcp "$TR_SEALED_GATEWAY_IP" "$p" -- tr-sealed tcp "$TR_SEALED_GATEWAY_IP" "$p"
  done
  start peer-sealed tr-sealed -- listen_tcp 4000
  local peer; peer=$(cip "tr-smoke-$RUNID-peer-sealed" tr-sealed)
  check_controlled "another container on tr-sealed ($peer:4000)" tcp "$peer" 4000 -- tr-sealed tcp "$peer" 4000
  for ip in "${HOST_IPS[@]}"; do
    check_controlled "host address $ip:$HOST_PORT" tcp "$ip" "$HOST_PORT" -- tr-sealed tcp "$ip" "$HOST_PORT"
  done
  check_controlled "internet (1.1.1.1:443)" tcp 1.1.1.1 443 -- tr-sealed tcp 1.1.1.1 443
  check_controlled "the resolver ($TR_WEB_RESOLVER_IP:53/udp)" dns_udp "$TR_WEB_RESOLVER_IP" -- \
    tr-sealed dns_udp "$TR_WEB_RESOLVER_IP"
  check blocked "metadata (169.254.169.254:80; no control possible)" tr-sealed tcp 169.254.169.254 80
}

t_dns_log() {
  section "dns-log"
  local name=trellis-smoke-$RUNID.example.com out src line
  out=$(probe tr-web -- dns_udp "$TR_WEB_RESOLVER_IP" "$name")
  [[ $out == open* ]] || { fail "lookup through the resolver failed: $out"; return; }
  src=${out#*src=}
  # TODO: how soon blocky's csv log shows a query; 30 s is a guess.
  for _ in $(seq 1 60); do
    line=$(grep -rhF -- "$name" "$DNS_LOG" 2>/dev/null | head -1 || true)
    [[ -z $line ]] || break
    sleep 0.5
  done
  if [[ -z $line ]]; then fail "$name isn't in $DNS_LOG after 30 s"; return; fi
  pass "the lookup is in $DNS_LOG"
  if [[ $line == *"$src"* ]]; then pass "logged with the client's own IP ($src)"
  else fail "logged without the client's IP $src: $(printable "$line")"; fi
}

# auth_status NETWORK HOST PORT METHOD PATH [NAME=VALUE...]: the status code; header values via the
# environment (BODY= for a body).
auth_status() {
  local net=$1 host=$2 port=$3 method=$4 path=$5 kv envs=() hdrs=() i=0; shift 5
  for kv in "$@"; do
    i=$((i + 1))
    local -x "SMOKE_V$i=${kv#*=}"
    envs+=(-e "SMOKE_V$i"); hdrs+=("${kv%%=*}=SMOKE_V$i")
  done
  probe "$net" "${envs[@]}" -- http_req "$method" "$host" "$port" "$path" "${hdrs[@]}"
}
expect_status() {   # expect_status WANT DESC NETWORK HOST PORT METHOD PATH [NAME=VALUE...]
  local want=$1 desc=$2 got; shift 2
  got=$(auth_status "$@")
  if [[ $got == "$want" ]]; then pass "$desc: $got"; else fail "$desc: wanted $want, got $got"; fi
}

CHAT_BODY='{"model":"smoke-not-a-model","messages":[{"role":"user","content":"x"}]}'
t_gateway_auth() {
  section "gateway-auth"
  local wrong="smoke-wrong-$RUNID" gw=$TR_WEB_GATEWAY_IP
  if killed; then
    local p got
    for p in 4000 3000 4100 4200; do
      got=$(probe tr-web -- tcp "$gw" "$p")
      if [[ $got != open* ]]; then pass "kill switch set: nothing on :$p ($got)"; else fail "kill switch set, but :$p accepts connections"; fi
    done
    return
  fi
  expect_status 401 ":4000 without a key" tr-web "$gw" 4000 POST /v1/chat/completions \
    "BODY=$CHAT_BODY" "content-type=application/json"
  expect_status 401 ":4000 with a wrong Bearer key" tr-web "$gw" 4000 POST /v1/chat/completions \
    "BODY=$CHAT_BODY" "content-type=application/json" "authorization=Bearer $wrong"
  expect_status 401 ":4000 with a wrong x-trellis-token" tr-web "$gw" 4000 POST /v1/messages \
    "BODY=$CHAT_BODY" "content-type=application/json" "x-trellis-token=$wrong"
  expect_status 401 ":4000 from tr-sealed without a key" tr-sealed "$TR_SEALED_GATEWAY_IP" 4000 POST \
    /v1/chat/completions "BODY=$CHAT_BODY" "content-type=application/json"
  # TODO: the MCP listener's path; strict apiKey should refuse any path.
  expect_status 401 ":3000 (MCP) without a key" tr-web "$gw" 3000 POST /mcp \
    "BODY={}" "content-type=application/json"
  expect_status 401 ":4100 (Telegram) without a key" tr-web "$gw" 4100 GET /bot000000:DUMMY/getMe
  expect_status 401 ":4100 (Telegram) with a wrong key" tr-web "$gw" 4100 GET /bot000000:DUMMY/getMe \
    "authorization=Basic $(printf 'smoke:%s' "$wrong" | base64 -w0)"
  # :4200 (GitHub, ADR 0032 step 4) speaks TLS, with the gateway's CA as the agents with a git grant get it
  local got
  local -x SMOKE_V1="token $wrong"
  for got in tr-web:"$gw" tr-sealed:"$TR_SEALED_GATEWAY_IP"; do
    got=$(probe "${got%%:*}" -v "$GW_DIR/tls/ca:/ca:ro" -e SMOKE_V1 -- https_req GET "${got#*:}" 4200 /api/v3/meta \
          /ca/gateway-ca.pem authorization=SMOKE_V1)
    if [[ $got == 401 ]]; then pass ":4200 (GitHub) with a wrong key, over TLS with the gateway's CA: 401"
    else fail ":4200 (GitHub) with a wrong key: wanted 401, got $got"; fi
  done
}

# ---------------------------------------------------------------- opt-in tests
t_scratch_agent() {
  local profile=${SCRATCH_PROFILE:-pi-sealed}
  section "scratch-agent (spawn and destroy smoke-${RUNID:0:6}, profile $profile)"
  if killed; then skip "kill switch set: spawn is refused"; return; fi
  local name=smoke-${RUNID:0:6} before out c net gw tok
  before=$(agent_starts)
  SCRATCH=$name
  if out=$(trellis spawn "$profile" "$name" 2>&1); then pass "trellis spawn: $(tail -1 <<<"$out")"
  else fail "trellis spawn failed: $(printable "$(tail -3 <<<"$out")")"; return; fi
  c=$(docker ps -a --filter label=trellis.role=agent --format '{{.Names}}' | grep -x -e "pi-$name" -e "zc-$name" | head -1 || true)
  [[ -n $c ]] || { fail "no container for $name"; return; }
  check_container "$c"
  net=$(docker inspect -f '{{range $k, $v := .NetworkSettings.Networks}}{{$k}}{{end}}' "$c")
  case "$net" in tr-web) gw=$TR_WEB_GATEWAY_IP ;; tr-sealed) gw=$TR_SEALED_GATEWAY_IP ;; *) fail "$c on network $net"; return ;; esac
  tok=$(<"$AGENTS_DIR/$name/token")
  # A model outside its allowedModels: auth passes, the request stops at the gateway (403), nothing upstream.
  expect_status 403 "$name's key, a model it may not use" "$net" "$gw" 4000 POST /v1/chat/completions \
    "BODY=$CHAT_BODY" "content-type=application/json" "authorization=Bearer $tok"
  same_agents "$before" "spawn" "$name"
  if out=$(trellis destroy "$name" 2>&1) && [[ $out == *revoked* ]]; then pass "trellis destroy: key revoked"
  else fail "trellis destroy: $(printable "$(tail -3 <<<"$out")")"; fi
  expect_status 401 "$name's old key after destroy" "$net" "$gw" 4000 POST /v1/chat/completions \
    "BODY=$CHAT_BODY" "content-type=application/json" "authorization=Bearer $tok"
  tok=""
  if [[ ! -e $AGENTS_DIR/$name ]] && ! docker container inspect "$c" >/dev/null 2>&1; then
    pass "its directory and container are gone"; SCRATCH=""
  else
    fail "$AGENTS_DIR/$name or $c is left"
  fi
  same_agents "$before" "destroy" "$name"
}

# claude-live (ADR 0034): the whole Claude path, once, with the real token in the gateway and only the
# placeholder in the agent. TODO: on the first run, list any Claude Code feature that fails quietly with the
# placeholder (it would call Anthropic outside the base URL: look for 401s in `trellis logs smoke-<id>`).
t_claude_live() {
  section "claude-live (one Claude call from a scratch pi-claude agent, smoke-${RUNID:0:6})"
  if killed; then skip "kill switch set: spawn is refused"; return; fi
  [[ -s $SECRETS/claude/operator.oauth_token ]] || { skip "no Claude token stored (bin/claude-token)"; return; }
  local name=smoke-${RUNID:0:6} out since ip n dns
  SCRATCH=$name
  if out=$(trellis spawn pi-claude "$name" 2>&1); then pass "trellis spawn pi-claude: $(tail -1 <<<"$out")"
  else fail "trellis spawn pi-claude failed: $(printable "$(tail -3 <<<"$out")")"; return; fi
  # Not grep -q: it exits at the first match, and docker's SIGPIPE would fail the pipeline (pipefail).
  if docker inspect -f '{{range .Config.Env}}{{println .}}{{end}}' "pi-$name" \
       | grep -x 'CLAUDE_CODE_OAUTH_TOKEN=sk-ant-oat01-trellis-placeholder-not-a-token' >/dev/null; then
    pass "its CLAUDE_CODE_OAUTH_TOKEN is the image's placeholder"
  else
    fail "pi-$name: CLAUDE_CODE_OAUTH_TOKEN isn't the image's placeholder"
  fi
  ip=$(docker inspect -f '{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}' "pi-$name" || true)
  since=$(date -u +%Y-%m-%dT%H:%M:%SZ)
  # trellis() is a function, which timeout can't run: the same command, spelled out.
  if out=$(printf 'Reply with the one word pong, and nothing else.\n' \
           | (cd / && timeout 300 sudo -n -u trellis "$TRELLIS" run "$name") 2>&1); then
    pass "trellis run: $(printable "$(tail -1 <<<"$out" | cut -c1-60)")"
  else
    fail "trellis run: $(printable "$(tail -3 <<<"$out")")"
  fi
  n=$(docker logs --since "$since" tr-gateway 2>&1 | python3 -I -c '
import json, sys
n = 0
for line in sys.stdin:
    try:
        r = json.loads(line)
    except ValueError:
        continue
    n += (isinstance(r, dict) and r.get("agentgateway.user") == sys.argv[1] and r.get("http.status") == 200
          and str(r.get("gen_ai.request.model", "")).startswith("claude-"))
print(n)' "$name" || true)
  if (( ${n:-0} > 0 )); then pass "the gateway logged $n successful claude-* call(s) for $name"
  else fail "no successful claude-* call for $name in the gateway log since $since (trellis logs gateway)"; fi
  # TODO: how soon blocky's csv log shows a query (see dns-log); the run above took a while.
  dns=$(grep -rhE -- "(^|[^0-9.])${ip//./\\.}([^0-9.]|\$)" "$DNS_LOG" 2>/dev/null \
        | grep -iE 'anthropic\.com|claude\.(ai|com)' | head -3 || true)
  if [[ -z $ip ]]; then skip "no IP for pi-$name: DNS log not checked"
  elif [[ -z $dns ]]; then pass "no lookup of an Anthropic host by $name ($ip) in $DNS_LOG"
  else fail "$name looked up Anthropic hosts itself: $(printable "$dns")"; fi
  if out=$(trellis destroy "$name" 2>&1) && [[ $out == *revoked* ]]; then pass "trellis destroy: key revoked"; SCRATCH=""
  else fail "trellis destroy: $(printable "$(tail -3 <<<"$out")")"; fi
}

# github (ADR 0032 step 4): the git route end to end, read-only, from a scratch agent with a git grant.
t_github() {
  local profile=${SCRATCH_PROFILE:-pi-lead}
  section "github (git and gh through the gateway from smoke-${RUNID:0:6}, profile $profile)"
  if killed; then skip "kill switch set: spawn is refused"; return; fi
  [[ -n "${GITHUB_APP_ID:-}" ]] || { skip "no GITHUB_APP_ID in site.env: no GitHub App"; return; }
  local name=smoke-${RUNID:0:6} out repo c
  repo=$(tr ' ' '\n' <<<"${GITHUB_REPOS:-}" | grep -m1 . | cut -d= -f2 || true)
  [[ $repo =~ ^[A-Za-z0-9-]+/[A-Za-z0-9._-]+$ ]] || { fail "GITHUB_REPOS names no owner/repo"; return; }
  local since i reloaded=""
  since=$(date -u +%Y-%m-%dT%H:%M:%SZ)
  if out=$(trellis github-token 2>&1); then pass "trellis github-token: $(tail -1 <<<"$out")"
  else fail "trellis github-token: $(printable "$(tail -3 <<<"$out")")"; return; fi
  # The gateway's file watcher logs the reload a moment after the write: wait up to 15s for one since $since.
  for ((i = 0; i < 15; i++)); do
    if docker logs --since "$since" tr-gateway 2>&1 | grep 'resource changed, reloading' | grep -q /tmp/github/; then
      reloaded=1; break
    fi
    sleep 1
  done
  if [[ -n $reloaded ]]; then
    pass "the gateway reloaded the token file written inside it (runsc)"
  else
    fail "no reload of /tmp/github in the gateway's log since the token was written"
  fi
  SCRATCH=$name
  if out=$(trellis spawn "$profile" "$name" 2>&1); then pass "trellis spawn $profile: $(tail -1 <<<"$out")"
  else fail "trellis spawn $profile failed: $(printable "$(tail -3 <<<"$out")")"; return; fi
  c=pi-$name
  if docker inspect -f '{{range .Config.Env}}{{println .}}{{end}}' "$c" | grep -E '(^GH_TOKEN=|=ghs_)' >/dev/null; then
    fail "$c holds a GitHub token in its environment"
  else
    pass "$c's environment holds no GitHub token (only its stand-in)"
  fi
  # inside the agent, as the agent: $1 the repo; each line "<check> <result>"
  out=$(docker exec "$c" sh -c '
    r=$1
    git ls-remote "https://github.com/$r" HEAD >/dev/null 2>&1 && echo "ls-remote ok" || echo "ls-remote failed"
    d=$(mktemp -d) && git -C "$d" init -q && git -C "$d" -c user.name=s -c user.email=s@s commit -q --allow-empty -m s       && git -C "$d" push --dry-run -q "https://github.com/$r" HEAD:refs/heads/agents/smoke-dry-run >/dev/null 2>&1       && echo "push-dry-run ok" || echo "push-dry-run failed"; rm -rf "$d"
    gh api "repos/$r" --jq .full_name >/dev/null 2>&1 && echo "gh-api ok" || echo "gh-api failed"
    echo "graphql $(gh api graphql -f query="{viewer{login}}" 2>&1 | grep -o "HTTP [0-9]*" | head -1)"
    echo "unmapped $(curl -s -o /dev/null -w "%{http_code}" -H "authorization: token $GH_ENTERPRISE_TOKEN"       "https://$GH_HOST/api/v3/repos/agentgateway/agentgateway")"
    echo "direct $(curl -s -m 10 -o /dev/null -w "%{http_code}" -H "authorization: token $GH_ENTERPRISE_TOKEN"       "https://api.github.com/repos/$r")"' _ "$repo" 2>&1 || true)
  local want
  for want in "ls-remote ok" "push-dry-run ok" "gh-api ok" "graphql HTTP 403" "unmapped 403" "direct 401"; do
    if grep -qx "$want" <<<"$out"; then pass "in $c: $want"
    else fail "in $c: wanted '$want'; got: $(printable "$(grep "^${want%% *} " <<<"$out" || echo nothing)")"; fi
  done
  if out=$(trellis destroy "$name" 2>&1) && [[ $out == *revoked* ]]; then pass "trellis destroy: key revoked"; SCRATCH=""
  else fail "trellis destroy: $(printable "$(tail -3 <<<"$out")")"; fi
}

t_gateway_swap() {
  section "gateway-swap (trellis up gateway, with the gateway running)"
  if killed; then skip "kill switch set"; return; fi
  running tr-gateway || { skip "the gateway isn't running"; return; }
  local before gw_before out
  before=$(agent_starts)
  gw_before=$(docker inspect -f '{{.Id}}' tr-gateway)
  if out=$(trellis up gateway 2>&1) && [[ $out == *"gateway up"* ]]; then pass "trellis up gateway: gateway up"
  else fail "trellis up gateway: $(printable "$(tail -3 <<<"$out")")"; fi
  if running tr-gateway && [[ "$(docker inspect -f '{{.Id}}' tr-gateway)" != "$gw_before" ]]; then
    pass "a new gateway container runs"
  else
    fail "the gateway container wasn't replaced, or isn't running"
  fi
  same_agents "$before" "gateway swap"
  local got=""
  for _ in $(seq 1 20); do
    got=$(auth_status tr-web "$TR_WEB_GATEWAY_IP" 4000 POST /v1/chat/completions "BODY=$CHAT_BODY")
    [[ $got == 401 ]] && break
    sleep 1
  done
  if [[ $got == 401 ]]; then pass "the new gateway answers :4000 (401 without a key)"; else fail "the new gateway: $got"; fi
}

t_firewall_reload() {
  section "firewall-reload (systemctl reload trellis-firewall)"
  local before
  before=$(agent_starts)
  if systemctl reload trellis-firewall; then pass "reloaded"; else fail "systemctl reload trellis-firewall failed"; fi
  if "$FIREWALL" --check >/dev/null 2>&1; then pass "web-firewall.sh --check"; else fail "web-firewall.sh --check after reload"; fi
  firewall_rules_once
  same_agents "$before" "firewall reload"
}

t_kill_all() {
  section "kill-all (trellis kill-all with the live agents; then resume)"
  if killed; then skip "the kill switch is already set"; return; fi
  local agents=() c out t0 t1 left
  mapfile -t agents < <(docker ps --filter label=trellis.role=agent --format '{{.Names}}' | sed -E 's/^(pi|zc)-//' | sort)
  note "agents running before: ${agents[*]:-none}"
  KILL_TEST_ACTIVE=1
  t0=$(date +%s)
  if out=$(trellis kill-all 2>&1) && [[ $out == *KILLED* ]]; then pass "kill-all: KILLED, in $(( $(date +%s) - t0 )) s"
  else fail "kill-all: $(printable "$(tail -3 <<<"$out")")"; fi
  left=$(docker ps --format '{{.Names}}' | grep -E '^(pi-|zc-|tr-gateway)' || true)
  if [[ -z $left ]]; then pass "no agent or gateway container runs"; else fail "still running: $(tr '\n' ' ' <<<"$left")"; fi
  if [[ "$(trellis status 2>&1 || true)" == *KILLED* ]]; then pass "status shows the banner"; else fail "status shows no KILLED banner"; fi
  note "waiting 15 s (longer than the units' RestartSec)"
  sleep 15
  left=$(docker ps --format '{{.Names}}' | grep -E '^(pi-|zc-|tr-gateway)' || true)
  if [[ -z $left ]]; then pass "still nothing running after 15 s"; else fail "restarted: $(tr '\n' ' ' <<<"$left")"; fi
  # The gateway started by hand comes up with the deny-all config: no listeners for agents.
  if systemctl start trellis-gateway; then
    for _ in $(seq 1 20); do running tr-gateway && break; sleep 0.5; done
    sleep 2
    local p got
    for p in 4000 3000 4100 4200; do
      got=$(probe tr-web -- tcp "$TR_WEB_GATEWAY_IP" "$p")
      if [[ $got != open* ]]; then pass "gateway under deny-all: nothing on :$p ($got)"; else fail "gateway under deny-all accepts :$p"; fi
    done
    if out=$(trellis kill-all 2>&1) && [[ $out == *KILLED* ]]; then pass "kill-all again: KILLED"
    else fail "kill-all again: $(printable "$(tail -3 <<<"$out")")"; fi
  else
    fail "systemctl start trellis-gateway failed under the kill switch"
  fi
  t1=$(date +%s)
  if out=$(trellis resume 2>&1); then pass "resume: $(grep -m1 'lifted' <<<"$out" || tail -1 <<<"$out")"
  else fail "resume: $(printable "$(tail -3 <<<"$out")")"; return; fi
  KILL_TEST_ACTIVE=0
  note "the plane was down for $(( $(date +%s) - t0 )) s ($(( $(date +%s) - t1 )) s of it resuming)"
  if running tr-gateway; then pass "gateway running after resume"; else fail "gateway not running after resume"; fi
  if (( ! RECREATE )); then
    note "--no-recreate: agents stay stopped; bring each back with: trellis recreate <agent>"
    return
  fi
  local a
  for a in "${agents[@]}"; do
    if out=$(trellis recreate "$a" 2>&1); then pass "recreate $a"; else fail "recreate $a: $(printable "$(tail -2 <<<"$out")")"; fi
  done
}

# ================================================================= run
echo "trellis smoke tests, run $RUNID: ${tests[*]}"
for t in "${tests[@]}"; do
  case "$t" in host|hardening|secrets|firewall-reload|claude-live) ;; *) probe_image; break ;; esac
done
for t in "${tests[@]}"; do "t_${t//-/_}"; done
section "Result"
echo "  $PASS passed, $FAIL failed, $SKIP skipped"
(( FAIL == 0 ))
