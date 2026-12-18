"""host/firewall/web-firewall.sh --dry-run (ADR 0022, 0024): the rules it would apply, checked by walking them
for a new connection, and the site.env values it refuses. Needs no root and runs no program."""
import ipaddress
import re
import shlex
import shutil
import subprocess
import unittest

from support import REPO, SITE_ENV, data_mkdtemp

FW = str(REPO / "host" / "firewall" / "web-firewall.sh")
WEB_GW, WEB_DNS, SEALED_GW = "172.30.10.2", "172.30.10.3", "172.30.20.2"   # from SITE_ENV
GW_PORTS = (3000, 4000, 4100)


def parse(text):
    """iptables-restore input -> ({chain: [rule argv]}, {(parent, bridge): chain})."""
    lines = text.splitlines()
    assert lines[0] == "*filter" and lines[-1] == "COMMIT", text
    chains, jumps = {}, {}
    for line in lines[1:-1]:
        if line.startswith(":"):
            chains[line[1:].split()[0]] = []
            continue
        a = shlex.split(line)
        if a[0] == "-A":
            chains[a[1]].append(a[2:])
        elif a[:3] == ["-I", a[1], "1"] and a[3] == "-i" and a[5] == "-j":
            jumps[(a[1], a[4])] = a[6]
        else:
            raise AssertionError(f"unexpected line: {line}")
    return chains, jumps


def verdict(rules, dst, proto, port):
    """The verdict for a new connection to dst:port, or RETURN if it falls off the chain. Fails on any match it
    doesn't model (a source match among them: no rule may trust a source address on an agent bridge)."""
    for r in rules:
        opts = dict(zip(r[::2], r[1::2]))
        if "--ctstate" in opts:
            continue                      # matches only ESTABLISHED,RELATED: not a new connection
        target = opts.pop("-j")
        if target == "LOG":
            continue
        opts.pop("-m", None)              # multiport: --dports below
        for k in set(opts) - {"-d", "-p", "--dport", "--dports"}:
            raise AssertionError(f"unmodelled match {k} in {r}")
        if "-d" in opts and ipaddress.ip_address(dst) not in ipaddress.ip_network(opts["-d"]):
            continue
        if "-p" in opts and opts["-p"] != proto:
            continue
        ports = opts.get("--dport") or opts.get("--dports")
        if ports and str(port) not in ports.split(","):
            continue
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
        self.tmp = data_mkdtemp("ap-fw-")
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
        self.assertEqual(set(jumps), {("DOCKER-USER", "br-ap-web"), ("INPUT", "br-ap-web"),
                                      ("DOCKER-USER", "br-ap-sealed"), ("INPUT", "br-ap-sealed")})
        return lambda parent, br, dst, proto, port: verdict(chains[jumps[(parent, br)]], dst, proto, port)

    def test_web_drops_private_and_metadata(self):
        v = self.rules()
        for dst in ("169.254.169.254", "10.0.0.1", "192.168.1.1", "127.0.0.1", "172.17.0.1", "100.100.100.100",
                    "172.30.10.200", "0.0.0.0", "224.0.0.1", "255.255.255.255"):
            for port in (80, 443):
                with self.subTest(dst=dst, port=port):
                    self.assertEqual(v("DOCKER-USER", "br-ap-web", dst, "tcp", port), "DROP")

    def test_web_internet_falls_through_to_docker(self):
        v = self.rules()
        for dst, port in (("1.1.1.1", 443), ("8.8.8.8", 80), ("140.82.112.3", 22)):
            self.assertEqual(v("DOCKER-USER", "br-ap-web", dst, "tcp", port), "RETURN", dst)

    def test_web_reaches_gateway_ports_and_resolver_dns_only(self):
        v = self.rules()
        for port in GW_PORTS:
            self.assertEqual(v("DOCKER-USER", "br-ap-web", WEB_GW, "tcp", port), "ACCEPT", port)
        for proto in ("udp", "tcp"):
            self.assertEqual(v("DOCKER-USER", "br-ap-web", WEB_DNS, proto, 53), "ACCEPT", proto)
        for dst, proto, port in ((WEB_GW, "tcp", 22), (WEB_GW, "udp", 53), (WEB_DNS, "tcp", 443),
                                 ("1.1.1.1", "udp", 53), ("1.1.1.1", "tcp", 53), ("1.1.1.1", "tcp", 853)):
            with self.subTest(dst=dst, proto=proto, port=port):
                self.assertEqual(v("DOCKER-USER", "br-ap-web", dst, proto, port), "DROP")

    def test_sealed_reaches_only_the_gateway(self):
        v = self.rules()
        for port in GW_PORTS:
            self.assertEqual(v("DOCKER-USER", "br-ap-sealed", SEALED_GW, "tcp", port), "ACCEPT", port)
        for dst, port in ((SEALED_GW, 22), ("172.30.20.3", 4000), ("172.30.20.200", 4000), ("1.1.1.1", 443),
                          ("169.254.169.254", 80)):
            with self.subTest(dst=dst, port=port):
                self.assertEqual(v("DOCKER-USER", "br-ap-sealed", dst, "tcp", port), "DROP")

    def test_host_is_closed_to_both_bridges(self):
        v = self.rules()
        for br, host in (("br-ap-web", "172.30.10.1"), ("br-ap-sealed", "172.30.20.1")):
            for proto, port in (("tcp", 22), ("udp", 53), ("tcp", 4000)):
                self.assertEqual(v("INPUT", br, host, proto, port), "DROP", (br, proto, port))

    def test_bad_site_env_is_refused(self):
        cases = {
            "AP_WEB_GATEWAY_IP": "172.30.99.2",           # outside its subnet
            "AP_SEALED_GATEWAY_IP": "172.30.20.200",      # inside the dynamic range
            "NET_WEB_SUBNET": "172.30.10.0/33",
            "NET_SEALED_SUBNET": "172.30.20/24",
            "NET_WEB_DYNAMIC_RANGE": "172.30.11.0/25",    # not inside the subnet
            "AP_WEB_RESOLVER_IP": "172.30.10.02",         # leading zero
        }
        for k, bad in cases.items():
            with self.subTest(k):
                p = self.dry_run(site_env(**{k: bad}))
                self.assertNotEqual(p.returncode, 0)
                self.assertEqual(p.stdout, "")
                self.assertIn(k, p.stderr)
        p = self.dry_run(site_env(AP_WEB_RESOLVER_IP=WEB_GW))
        self.assertNotEqual(p.returncode, 0)
        self.assertIn("are equal", p.stderr)
        p = self.dry_run(site_env(AP_SEALED_GATEWAY_IP=""))
        self.assertNotEqual(p.returncode, 0)
        self.assertIn("AP_SEALED_GATEWAY_IP is not set", p.stderr)
        p = self.dry_run()
        self.assertNotEqual(p.returncode, 0)
        self.assertIn("missing", p.stderr)


if __name__ == "__main__":
    unittest.main()
