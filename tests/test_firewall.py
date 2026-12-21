"""host/firewall/web-firewall.sh --dry-run (ADR 0022, 0024): the rules it would apply, checked by walking them
for a new connection, and the site.env values it refuses. Needs no root and runs no program."""
import ipaddress
import re
import shlex
import shutil
import subprocess
import unittest
from pathlib import Path

from support import REPO, SITE_ENV, data_mkdtemp, load_render

FW = str(REPO / "host" / "firewall" / "web-firewall.sh")
WEB_GW, WEB_DNS, SEALED_GW = "172.30.10.2", "172.30.10.3", "172.30.20.2"   # from SITE_ENV
GW_PORTS = (3000, 4000, 4100, 4200)   # MCP, LLM, Telegram, GitHub (ADR 0032)
BROKER = "172.30.30.1"                                                    # NET_MCP_SUBNET's first address


def parse(text):
    """iptables-restore input -> ({chain: [rule argv]}, [(parent, match argv, chain)]), the jumps in the order a
    packet meets them (each is inserted at the top of its parent)."""
    lines = text.splitlines()
    assert lines[0] == "*filter" and lines[-1] == "COMMIT", text
    chains, jumps = {}, []
    for line in lines[1:-1]:
        if line.startswith(":"):
            chains[line[1:].split()[0]] = []
            continue
        a = shlex.split(line)
        if a[0] == "-A":
            chains[a[1]].append(a[2:])
        elif a[0] == "-I" and a[2] == "1" and a[-2] == "-j":
            jumps.insert(0, (a[1], a[3:-2], a[-1]))
        else:
            raise AssertionError(f"unexpected line: {line}")
    return chains, jumps


def matches(opts, iface, dst, proto, port):
    """Whether a new connection arriving on iface for dst:port matches these options. Fails on any option it
    doesn't model (a source match among them: no rule may trust a source address on an agent bridge)."""
    for k in set(opts) - {"-i", "-d", "-p", "--dport", "--dports", "-m"}:
        raise AssertionError(f"unmodelled match {k} in {opts}")
    assert opts.get("-m", "multiport") == "multiport", opts        # multiport: --dports below
    if "-i" in opts and opts["-i"] != iface:
        return False
    if "-d" in opts and ipaddress.ip_address(dst) not in ipaddress.ip_network(opts["-d"]):
        return False
    if "-p" in opts and opts["-p"] != proto:
        return False
    ports = opts.get("--dport") or opts.get("--dports")
    return not ports or str(port) in ports.split(",")


def verdict(rules, *packet):
    """The verdict of one chain for a new connection, or RETURN if it falls off the chain."""
    for r in rules:
        opts = dict(zip(r[::2], r[1::2]))
        if "--ctstate" in opts:
            continue                      # matches only ESTABLISHED,RELATED: not a new connection
        target = opts.pop("-j")
        if target != "LOG" and matches(opts, *packet):
            return target
    return "RETURN"


def site_env(**changes):
    text = SITE_ENV
    for k, v in changes.items():
        text, n = re.subn(rf"^{k}=.*$", f"{k}={v}", text, flags=re.M)
        assert n == 1, k
    return text


class Firewall(unittest.TestCase):
    def setUp(self):
        self.tmp = data_mkdtemp("tr-fw-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        (self.tmp / "bin").mkdir()

    def dry_run(self, text=None):
        """Run it on a site.env holding text (none: no site.env at all)."""
        path = self.tmp / "site.env"
        path.unlink(missing_ok=True)
        if text is not None:
            path.write_text(text)
        # An empty PATH: the dry run must not need iptables, ip, or any other program.
        return subprocess.run(["/bin/bash", FW, "--dry-run", str(path)], capture_output=True, text=True,
                              env={"PATH": str(self.tmp / "bin"), "LANG": "C"})

    def rules(self):
        p = self.dry_run(SITE_ENV)
        self.assertEqual(p.returncode, 0, p.stderr)
        chains, jumps = parse(p.stdout)
        self.assertEqual({(parent, " ".join(m), ch) for parent, m, ch in jumps},
                         {("DOCKER-USER", "-i br-tr-web", "TR-WEB-EGRESS"), ("INPUT", "-i br-tr-web", "TR-WEB-INPUT"),
                          ("DOCKER-USER", "-i br-tr-sealed", "TR-SEALED-FWD"),
                          ("INPUT", "-i br-tr-sealed", "TR-SEALED-INPUT"),
                          ("INPUT", "-p tcp --dport 3100", "TR-BROKER-INPUT"),
                          ("INPUT", "-p tcp --dport 3101", "TR-BROKER-INPUT")})
        self.assertEqual(len(jumps), 6)

        def v(parent, iface, *packet):
            """Our verdict for a new connection arriving on iface, through every jump in parent that it meets;
            RETURN: none of our chains decided (Docker's rules and the chain's policy do)."""
            for par, match, ch in jumps:
                if par == parent and matches(dict(zip(match[::2], match[1::2])), iface, *packet):
                    target = verdict(chains[ch], iface, *packet)
                    if target != "RETURN":
                        return target
            return "RETURN"
        return v

    def test_web_drops_private_and_metadata(self):
        v = self.rules()
        for dst in ("169.254.169.254", "10.0.0.1", "192.168.1.1", "127.0.0.1", "172.17.0.1", "100.100.100.100",
                    "172.30.10.200", "0.0.0.0", "224.0.0.1", "255.255.255.255"):
            for port in (80, 443):
                with self.subTest(dst=dst, port=port):
                    self.assertEqual(v("DOCKER-USER", "br-tr-web", dst, "tcp", port), "DROP")

    def test_web_internet_falls_through_to_docker(self):
        v = self.rules()
        for dst, port in (("1.1.1.1", 443), ("8.8.8.8", 80), ("140.82.112.3", 22)):
            self.assertEqual(v("DOCKER-USER", "br-tr-web", dst, "tcp", port), "RETURN", dst)

    def test_web_reaches_gateway_ports_and_resolver_dns_only(self):
        v = self.rules()
        for port in GW_PORTS:
            self.assertEqual(v("DOCKER-USER", "br-tr-web", WEB_GW, "tcp", port), "ACCEPT", port)
        for proto in ("udp", "tcp"):
            self.assertEqual(v("DOCKER-USER", "br-tr-web", WEB_DNS, proto, 53), "ACCEPT", proto)
        for dst, proto, port in ((WEB_GW, "tcp", 22), (WEB_GW, "tcp", 4101), (WEB_GW, "udp", 53), (WEB_DNS, "tcp", 443),
                                 ("1.1.1.1", "udp", 53), ("1.1.1.1", "tcp", 53), ("1.1.1.1", "tcp", 853)):
            with self.subTest(dst=dst, proto=proto, port=port):
                self.assertEqual(v("DOCKER-USER", "br-tr-web", dst, proto, port), "DROP")

    def test_sealed_reaches_only_the_gateway(self):
        v = self.rules()
        for port in GW_PORTS:
            self.assertEqual(v("DOCKER-USER", "br-tr-sealed", SEALED_GW, "tcp", port), "ACCEPT", port)
        for dst, port in ((SEALED_GW, 22), ("172.30.20.3", 4000), ("172.30.20.200", 4000), ("1.1.1.1", 443),
                          ("169.254.169.254", 80)):
            with self.subTest(dst=dst, port=port):
                self.assertEqual(v("DOCKER-USER", "br-tr-sealed", dst, "tcp", port), "DROP")

    def test_host_is_closed_to_both_bridges(self):
        v = self.rules()
        for br, host in (("br-tr-web", "172.30.10.1"), ("br-tr-sealed", "172.30.20.1")):
            for proto, port in (("tcp", 22), ("udp", 53), ("tcp", 4000)):
                self.assertEqual(v("INPUT", br, host, proto, port), "DROP", (br, proto, port))

    def test_broker_port_is_the_gateway_networks_alone(self):
        # ADR 0032, 0039: the broker and Tendril trust the gateway's header, so only br-tr-mcp (the gateway) may
        # connect, whether or not the site has Tendril
        v = self.rules()
        for port in (3100, 3101):
            self.assertEqual(v("INPUT", "br-tr-mcp", BROKER, "tcp", port), "ACCEPT")
            for iface in ("lo", "br-tr-web", "br-tr-sealed", "br-tr-egress", "docker0", "eno1", "tailscale0"):
                for dst in (BROKER, "127.0.0.1", "192.168.1.10"):
                    with self.subTest(iface=iface, dst=dst, port=port):
                        self.assertEqual(v("INPUT", iface, dst, "tcp", port), "DROP")
            self.assertEqual(v("INPUT", "br-tr-mcp", "192.168.1.10", "tcp", port), "DROP")
        self.assertEqual(v("INPUT", "eno1", "192.168.1.10", "tcp", 22), "RETURN")   # nothing else changes
        self.assertEqual(v("INPUT", "br-tr-web", BROKER, "tcp", 22), "DROP")

    def test_broker_firewall_render_agree(self):
        # one address and port in three places: what the broker binds, the gateway's target, the open port
        import test_broker
        subnet = re.search(r"^NET_MCP_SUBNET=(.*)$", SITE_ENV, re.M).group(1)
        addr, port = test_broker.load_broker().listen_addr(subnet)
        self.assertEqual((addr, port), (BROKER, 3100))
        render = load_render()
        self.assertEqual(str(render.mcp_host(subnet)), addr)
        self.assertEqual(render.BROKER_PORT, port)
        self.assertIn(f"BROKER_PORT={port} ", Path(FW).read_text())
        self.assertIn(f"TENDRIL_PORT={render.TENDRIL_PORT} ", Path(FW).read_text())

    def test_uninstall_removes_every_jump(self):
        # uninstall.sh keeps its own copy of the list (it can't rely on /opt/trellis still being there)
        _, jumps = parse(self.dry_run(SITE_ENV).stdout)
        text = (REPO / "uninstall.sh").read_text()
        listed = set(re.findall(r'"((?:DOCKER-USER|INPUT)\|[^"|]+\|TR-[A-Z-]+)"', text))
        self.assertEqual(listed, {f"{parent}|{' '.join(m)}|{ch}" for parent, m, ch in jumps})

    def test_bad_site_env_is_refused(self):
        cases = {
            "NET_MCP_SUBNET": "172.30.30/24",
            "TR_WEB_GATEWAY_IP": "172.30.99.2",           # outside its subnet
            "TR_SEALED_GATEWAY_IP": "172.30.20.200",      # inside the dynamic range
            "NET_WEB_SUBNET": "172.30.10.0/33",
            "NET_SEALED_SUBNET": "172.30.20/24",
            "NET_WEB_DYNAMIC_RANGE": "172.30.11.0/25",    # not inside the subnet
            "TR_WEB_RESOLVER_IP": "172.30.10.02",         # leading zero
        }
        for k, bad in cases.items():
            with self.subTest(k):
                p = self.dry_run(site_env(**{k: bad}))
                self.assertNotEqual(p.returncode, 0)
                self.assertEqual(p.stdout, "")
                self.assertIn(k, p.stderr)
        p = self.dry_run(site_env(TR_WEB_RESOLVER_IP=WEB_GW))
        self.assertNotEqual(p.returncode, 0)
        self.assertIn("are equal", p.stderr)
        p = self.dry_run(site_env(TR_SEALED_GATEWAY_IP=""))
        self.assertNotEqual(p.returncode, 0)
        self.assertIn("TR_SEALED_GATEWAY_IP is not set", p.stderr)
        p = self.dry_run()
        self.assertNotEqual(p.returncode, 0)
        self.assertIn("missing", p.stderr)


if __name__ == "__main__":
    unittest.main()
