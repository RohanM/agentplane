"""The rendered gateway config, checked by the pinned agentgateway binary (--validate-only), ADR 0022.

tests/run.sh finds or downloads the binary (versions.env pins it) and passes it in AGENTGATEWAY_BIN; without
it these tests are skipped. The binary runs natively, offline, on a config rendered from fake agents.
"""
import hashlib
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import yaml

from support import PROFILES, REPO, token

from test_render import EXPECTED_FAILING

BIN = os.environ.get("AGENTGATEWAY_BIN", "")
CHAT_ID = "123456789"


def pinned_sha256():
    m = re.search(r"^AGENTGATEWAY_SHA256=([0-9a-f]{64})$", (REPO / "versions.env").read_text(), re.M)
    return m.group(1)


class AgwCase(unittest.TestCase):
    """The pinned binary, checked; a scratch directory; a config rendered from fake agents."""
    @classmethod
    def setUpClass(cls):
        h = hashlib.sha256()
        with open(BIN, "rb") as f:
            for chunk in iter(lambda: f.read(1 << 20), b""):
                h.update(chunk)
        if h.hexdigest() != pinned_sha256():
            raise AssertionError(f"{BIN}: sha256 doesn't match versions.env")

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="ap-agw-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.key = self.tmp / "opencode_go_api_key"
        self.key.write_text("fake-key\n")

    def rendered(self, agents, raw=False):
        d = self.tmp / "agents"
        d.mkdir()
        for name, profile in agents:
            (d / name).mkdir()
            (d / name / "profile").write_text(profile + "\n")
            (d / name / "token").write_text(token() + "\n")
        self.notify_key = token()
        (self.tmp / "notify_key").write_text(self.notify_key)
        p = subprocess.run(["python3", "-I", str(REPO / "bin" / "render.py"), "gateway",
                            str(REPO / "gateway" / "config.template.yaml"), str(d), str(PROFILES),
                            str(self.tmp / "notify_key"), CHAT_ID],
                           capture_output=True, text=True, check=True)
        # The provider key is a file the gateway reads at load time; /run/secrets doesn't exist here.
        text = p.stdout.replace("/run/secrets/opencode_go_api_key", str(self.key))
        code = [l for l in p.stdout.splitlines() if not l.lstrip().startswith("#")]
        self.assertEqual(sum("/run/secrets/" in l for l in code), 1, "a new secret file: give the test a fake one")
        return p.stdout if raw else text

    def validate(self, text):
        cfg = self.tmp / "config.yaml"
        cfg.write_text(text)
        return subprocess.run([BIN, "-f", str(cfg), "--validate-only"], capture_output=True, text=True,
                              cwd=self.tmp, timeout=30,
                              env={"PATH": "/usr/bin:/bin", "TELEGRAM_BOT_TOKEN": "000000:fake",
                                   "SESSION_KEY": "0" * 64})



@unittest.skipUnless(BIN, "no agentgateway binary (tests/run.sh fetches it; offline or --offline: skipped)")
class GatewayValidate(AgwCase):
    def test_every_profile(self):
        profiles = sorted(p.stem for p in PROFILES.glob("*.yaml") if p.stem not in EXPECTED_FAILING)
        agents = [(f"agent-{i}", prof) for i, prof in enumerate(profiles)]
        p = self.validate(self.rendered(agents))
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertIn("valid", p.stdout + p.stderr)

    def test_no_agents(self):
        p = self.validate(self.rendered([]))
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)

    def test_deny_all_config(self):
        # kill-all installs it as-is (ADR 0023)
        p = self.validate((REPO / "gateway" / "deny-all.yaml").read_text())
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)

    def test_agw_validate(self):
        # images/pi/agw-validate, the dev image's wrapper (ADR 0021), with this binary as `agentgateway`
        bindir = self.tmp / "bin"
        bindir.mkdir()
        (bindir / "agentgateway").symlink_to(BIN)
        good = self.tmp / "good.yaml"
        good.write_text(self.rendered([("a", "web"), ("b", "pi-claude")], raw=True))   # /run/secrets as rendered
        bad = self.tmp / "bad.yaml"
        bad.write_text(good.read_text().replace("mode: strict", "mode: bogus", 1))
        env = {"PATH": f"{bindir}:/usr/bin:/bin"}
        agw = str(REPO / "images" / "pi" / "agw-validate")
        p = subprocess.run([agw, str(good)], env=env, capture_output=True, text=True, timeout=30)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        p = subprocess.run([agw, str(bad)], env=env, capture_output=True, text=True, timeout=30)
        self.assertNotEqual(p.returncode, 0)

    def test_broken_config_is_rejected(self):
        # proves the binary checks what these tests rely on: the key entries' shape
        text = self.rendered([("a", "pi-web")])
        cfg = yaml.safe_load(text)
        self.assertTrue(cfg["llm"]["policies"]["apiKey"]["keys"])
        p = self.validate(text.replace('"onBudgetExceeded":"Block"', '"onBudgetExceeded":"Bogus"'))
        self.assertNotEqual(p.returncode, 0)
        p = self.validate(text.replace("mode: strict", "mode: bogus", 1))
        self.assertNotEqual(p.returncode, 0)


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class MockTelegram(BaseHTTPRequestHandler):
    """Records what reaches "Telegram" (path, headers, body) and answers ok."""
    seen = []

    def log_message(self, *a):
        pass

    def do_POST(self):
        body = self.rfile.read(int(self.headers.get("Content-Length", 0)))
        MockTelegram.seen.append((self.path, dict(self.headers), body))
        out = b'{"ok":true,"result":{}}'
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(out)))
        self.end_headers()
        self.wfile.write(out)


@unittest.skipUnless(BIN, "no agentgateway binary (tests/run.sh fetches it; offline or --offline: skipped)")
class NotifyRoute(AgwCase):
    """ADR 0029: the rendered notify listener and route, run natively against a mock Telegram. Only those two
    are taken from the rendered config (ports made free, the backend made the mock, without TLS), so the test
    exercises the real key list and authorization rule."""

    def test_notify_route(self):
        cfg = yaml.safe_load(self.rendered([("a", "web"), ("b", "pi-web")]))
        listener = cfg["gateways"]["notify"]
        route, = [r for r in cfg["routes"] if r["name"] == "notify"]
        agent_tokens = [k["key"] for k in cfg["llm"]["policies"]["apiKey"]["keys"]]
        mock = ThreadingHTTPServer(("127.0.0.1", 0), MockTelegram)
        MockTelegram.seen = []
        threading.Thread(target=mock.serve_forever, daemon=True).start()
        self.addCleanup(mock.server_close)
        self.addCleanup(mock.shutdown)
        port = free_port()
        listener["port"] = port
        del route["policies"]["urlRewrite"]["authority"]
        route["backends"] = [{"host": f"127.0.0.1:{mock.server_address[1]}"}]
        test_cfg = {"config": {f"{k}Addr": f"127.0.0.1:{free_port()}" for k in ("admin", "readiness", "stats")},
                    "gateways": {"notify": listener}, "routes": [route]}
        (self.tmp / "notify.yaml").write_text(yaml.safe_dump(test_cfg))
        log = open(self.tmp / "agw.log", "w")
        self.addCleanup(log.close)
        gw = subprocess.Popen([BIN, "-f", str(self.tmp / "notify.yaml")], cwd=self.tmp, stdout=log,
                              stderr=subprocess.STDOUT, env={"PATH": "/usr/bin:/bin", "TELEGRAM_BOT_TOKEN": "999:REAL"})
        self.addCleanup(gw.wait, 10)
        self.addCleanup(gw.terminate)
        url = f"http://127.0.0.1:{port}/sendMessage"

        def post(body, key=self.notify_key, ctype="application/json", query=""):
            headers = {"content-type": ctype} if ctype else {}
            if key:
                headers["x-agentplane-notify"] = key
            req = urllib.request.Request(url + query, data=body, headers=headers, method="POST")
            try:
                with urllib.request.urlopen(req, timeout=5) as r:
                    return r.status
            except urllib.error.HTTPError as e:
                return e.code

        for _ in range(100):
            try:
                with socket.create_connection(("127.0.0.1", port), timeout=0.2):
                    break
            except OSError:
                time.sleep(0.1)
        else:
            self.fail("the gateway didn't listen: " + (self.tmp / "agw.log").read_text())
        good = subprocess.run([sys.executable, "-I", str(REPO / "bin" / "render.py"), "notify-body", CHAT_ID],
                              input="issue ap-1: merged \u00e9".encode(), capture_output=True, check=True).stdout
        self.assertEqual(post(good), 200)
        path, headers, body = MockTelegram.seen[-1]
        self.assertEqual(path, "/bot999:REAL/sendMessage")
        self.assertEqual(json.loads(body), json.loads(good))
        self.assertNotIn("x-agentplane-notify", {h.lower() for h in headers})
        n = len(MockTelegram.seen)
        msg = lambda **kw: json.dumps({"chat_id": int(CHAT_ID), "text": "hi", **kw}).encode()
        for name, args, want in (
                ("no key", dict(body=good, key=None), 401),
                ("an agent's token", dict(body=good, key=agent_tokens[0]), 401),
                ("another chat", dict(body=msg(chat_id=1)), 403),
                ("chat id as a string", dict(body=msg(chat_id=CHAT_ID)), 403),
                ("parse_mode", dict(body=msg(parse_mode="HTML")), 403),
                ("reply_markup", dict(body=msg(reply_markup={"inline_keyboard": []})), 403),
                ("empty text", dict(body=msg(text="")), 403),
                ("text not a string", dict(body=msg(text=5)), 403),
                ("4097 characters", dict(body=msg(text="x" * 4097)), 403),
                ("a query string", dict(body=good, query="?chat_id=1"), 403),
                ("a query ending like the path", dict(body=good, query="?chat_id=1&a=/sendMessage"), 403),
                ("a form body", dict(body=b"chat_id=1&text=hi", ctype="application/x-www-form-urlencoded"), 403),
                ("not JSON", dict(body=b"nope"), 403)):
            with self.subTest(name):
                self.assertEqual(post(**args), want)
        self.assertEqual(len(MockTelegram.seen), n, "a refused request reached Telegram")
        self.assertEqual(post(msg(text="x" * 4096)), 200)



if __name__ == "__main__":
    unittest.main()
