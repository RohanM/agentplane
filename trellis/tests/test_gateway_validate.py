"""The rendered gateway config, checked by the pinned agentgateway binary (--validate-only), ADR 0022.

tests/run.sh finds or downloads the binary (versions.env pins it) and passes it in AGENTGATEWAY_BIN; without
it these tests are skipped. The binary runs natively, offline, on a config rendered from fake agents.
"""
import base64
import hashlib
import http.client
import json
import os
import re
import shutil
import socket
import ssl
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

BIN = os.environ.get("AGENTGATEWAY_BIN", "")
GH_BIN = os.environ.get("GH_TEST_BIN", "")   # the pi image's gh (versions.env GH_*), fetched by tests/run.sh
CHAT_ID = "123456789"
MCP_SUBNET = "172.30.30.0/24"
CLAUDE_TOKEN = "sk-ant-oat01-" + "R" * 60   # the operator's token, as the gateway reads it from its file
PLACEHOLDER = "sk-ant-oat01-trellis-placeholder-not-a-token"   # images/pi/Dockerfile
GITHUB_REPOS = "pergola=acme/pergola tools=acme/tools"
GITHUB_TOKEN = "ghs_" + "R-r.R" * 77           # the App's installation token, as the gateway reads it from its files


def gateway_tls(gw_dir):
    """The gateway's certificate and CA as trellis makes them (lib/trellis/github.sh ensure_gateway_tls), in
    gw_dir/tls; returns that path."""
    subprocess.run(["bash", "-c", 'set -euo pipefail; die() { echo "$*" >&2; exit 1; }; say() { :; }; '
                    f'GW_DIR={gw_dir}; SECRETS=/nonexistent; source "$1"; ensure_gateway_tls', "_",
                    str(REPO / "lib" / "trellis" / "github.sh")], check=True, timeout=60)
    return Path(gw_dir) / "tls"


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
        self.tmp = Path(tempfile.mkdtemp(prefix="tr-agw-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.key = self.tmp / "opencode_go_api_key"
        self.key.write_text("fake-key\n")
        self.claude = self.tmp / "claude_oauth_token"
        self.claude.write_text(CLAUDE_TOKEN)
        # the GitHub token's files (the gateway's tmpfs, ADR 0032 step 4), and its certificate
        self.github = self.tmp / "github"
        self.github.mkdir()
        (self.github / "api_token").write_text(GITHUB_TOKEN)
        (self.github / "git_basic").write_text(base64.b64encode(f"x-access-token:{GITHUB_TOKEN}".encode()).decode())
        self.tls = gateway_tls(self.tmp)

    def rendered(self, agents, raw=False, claude="yes", profiles=PROFILES, tendril=""):
        d = self.tmp / "agents"
        d.mkdir()
        self.tokens = {}
        for name, profile, *tags in agents:
            (d / name).mkdir()
            (d / name / "profile").write_text(profile + "\n")
            if tags:   # ADR 0041: KEY=VALUE lines, as trellis spawn writes them
                (d / name / "tags").write_text("".join(f"{k}={v}\n" for k, v in tags[0].items()))
            self.tokens[name] = token()
            (d / name / "token").write_text(self.tokens[name] + "\n")
        self.notify_key = token()
        (self.tmp / "notify_key").write_text(self.notify_key)
        p = subprocess.run(["python3", "-I", str(REPO / "bin" / "render.py"), "gateway",
                            str(REPO / "gateway" / "config.template.yaml"), str(d), str(profiles),
                            str(self.tmp / "notify_key"), CHAT_ID, claude, MCP_SUBNET, GITHUB_REPOS, tendril],
                           capture_output=True, text=True, check=True)
        # Files the gateway reads at load time; /run/secrets, /tmp/github and /data don't exist here.
        text = (p.stdout.replace("/run/secrets/opencode_go_api_key", str(self.key))
                .replace("/run/secrets/claude_oauth_token", str(self.claude))
                .replace("/tmp/github/", f"{self.github}/").replace("/data/tls/", f"{self.tls}/"))
        code = [l for l in text.splitlines() if not l.lstrip().startswith("#")]
        self.assertFalse([l for l in code if re.search("/run/secrets/|/tmp/github/|/data/tls/", l)],
                         "a new file the gateway reads: give the test a fake one")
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
        profiles = sorted(p.stem for p in PROFILES.glob("*.yaml"))
        agents = [(f"agent-{i}", prof) for i, prof in enumerate(profiles)]
        p = self.validate(self.rendered(agents))
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertIn("valid", p.stdout + p.stderr)

    def test_no_agents(self):
        p = self.validate(self.rendered([]))
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)

    def test_with_tendril(self):
        # ADR 0039: the second target and its rules, for every profile
        profiles = sorted(p.stem for p in PROFILES.glob("*.yaml"))
        p = self.validate(self.rendered([(f"agent-{i}", prof) for i, prof in enumerate(profiles)], tendril="tendril"))
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)

    def test_without_claude_token(self):
        # ADR 0034: no token file, no auth on the claude-* route (and no key allowed it); still valid
        p = self.validate(self.rendered([("a", "pi-claude")], claude="no"))
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)

    def test_missing_token_file_is_refused(self):
        # why render.py must say "no" when trellis mounts nothing: the gateway refuses a missing file
        self.claude.unlink()
        p = self.validate(self.rendered([("a", "pi-claude")]))
        self.assertNotEqual(p.returncode, 0)
        self.assertIn("claude_oauth_token", p.stdout + p.stderr)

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
        good.write_text(self.rendered([("a", "web"), ("b", "pi-claude"), ("c", "pi-lead")], raw=True))   # as rendered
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

    def test_missing_github_token_file_is_refused(self):
        # why images/gateway/gateway-start makes the files before the gateway starts
        text = self.rendered([])
        (self.github / "git_basic").unlink()
        p = self.validate(text)
        self.assertNotEqual(p.returncode, 0)
        self.assertIn("git_basic", p.stdout + p.stderr)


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
                headers["x-trellis-notify"] = key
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
                              input="issue tr-1: merged \u00e9".encode(), capture_output=True, check=True).stdout
        self.assertEqual(post(good), 200)
        path, headers, body = MockTelegram.seen[-1]
        self.assertEqual(path, "/bot999:REAL/sendMessage")
        self.assertEqual(json.loads(body), json.loads(good))
        self.assertNotIn("x-trellis-notify", {h.lower() for h in headers})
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



class MockAnthropic(BaseHTTPRequestHandler):
    """Records what reaches "Anthropic" (path and headers, repeats kept) and answers with a short message."""
    seen = []

    def log_message(self, *a):
        pass

    def do_POST(self):
        self.rfile.read(int(self.headers.get("Content-Length", 0)))
        MockAnthropic.seen.append((self.path, self.headers))
        out = json.dumps({"id": "msg_1", "type": "message", "role": "assistant", "model": "claude-opus-5-5",
                          "content": [{"type": "text", "text": "pong"}], "stop_reason": "end_turn",
                          "usage": {"input_tokens": 3, "output_tokens": 1}}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(out)))
        self.end_headers()
        self.wfile.write(out)


@unittest.skipUnless(BIN, "no agentgateway binary (tests/run.sh fetches it; offline or --offline: skipped)")
class ClaudeRoute(AgwCase):
    """ADR 0034: the rendered LLM listener (keys, the claude-* route's auth and rule), run natively against a
    mock Anthropic. Only the upstream (the mock, without TLS), the ports and the token file (a fake) change,
    so the test exercises the real key list, auth and authorization rule."""

    def test_claude_route(self):
        cfg = yaml.safe_load(self.rendered([("cl", "pi-claude", {"goal": "G-12", "task": "T-345"}), ("go", "pi-web")]))
        llm = cfg["llm"]
        keys = {k["metadata"]["name"]: k["key"] for k in llm["policies"]["apiKey"]["keys"]}
        mock = ThreadingHTTPServer(("127.0.0.1", 0), MockAnthropic)
        MockAnthropic.seen = []
        threading.Thread(target=mock.serve_forever, daemon=True).start()
        self.addCleanup(mock.server_close)
        self.addCleanup(mock.shutdown)
        llm["models"] = [m for m in llm["models"] if m["name"] == "claude-*"]
        llm["models"][0]["params"]["baseUrl"] = f"http://127.0.0.1:{mock.server_address[1]}/v1"
        llm["port"] = port = free_port()
        test_cfg = {"config": {**{f"{k}Addr": f"127.0.0.1:{free_port()}" for k in ("admin", "readiness", "stats")},
                               "database": {"url": f"sqlite://{self.tmp}/gateway.db"},   # the keys' budgets
                               "logging": {"format": "json"}},
                    "llm": llm, "frontendPolicies": cfg["frontendPolicies"]}
        (self.tmp / "claude.yaml").write_text(yaml.safe_dump(test_cfg))
        log = open(self.tmp / "agw.log", "w")
        self.addCleanup(log.close)
        gw = subprocess.Popen([BIN, "-f", str(self.tmp / "claude.yaml")], cwd=self.tmp, stdout=log,
                              stderr=subprocess.STDOUT, env={"PATH": "/usr/bin:/bin", "SESSION_KEY": "0" * 64})
        self.addCleanup(gw.wait, 10)
        self.addCleanup(gw.terminate)
        claude_code = {"user-agent": "claude-cli/2.1.321 (external, sdk-ts, agent-sdk/0.3.321)",
                       "authorization": f"Bearer {PLACEHOLDER}", "anthropic-beta": "oauth-2025-04-20",
                       "anthropic-version": "2023-06-01"}

        def post(key=None, **headers):
            h = {"content-type": "application/json", **claude_code, **headers}
            if key:
                h["x-trellis-token"] = keys[key]
            body = json.dumps({"model": "claude-opus-5-5", "max_tokens": 5,
                               "messages": [{"role": "user", "content": "ping"}]}).encode()
            req = urllib.request.Request(f"http://127.0.0.1:{port}/v1/messages", data=body, headers=h, method="POST")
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
        self.assertEqual(post("cl"), 200)
        path, headers = MockAnthropic.seen[-1]
        self.assertEqual(path, "/v1/messages")
        self.assertEqual(headers.get_all("authorization"), [f"Bearer {CLAUDE_TOKEN}"])   # replaced, not added
        self.assertEqual(headers["anthropic-beta"], "oauth-2025-04-20")
        self.assertEqual(headers["anthropic-version"], "2023-06-01")
        self.assertIsNone(headers["x-trellis-token"])
        n = len(MockAnthropic.seen)
        for name, args, want in (
                ("a key without claude-*", dict(key="go"), 403),
                ("no key, the placeholder only", dict(), 401),
                ("no key at all", dict(authorization=""), 401),
                ("another client", dict(key="cl", **{"user-agent": "curl/8.5.0"}), 403)):
            with self.subTest(name):
                self.assertEqual(post(**args), want)
        self.assertEqual(len(MockAnthropic.seen), n, "a refused request reached Anthropic")
        gw.terminate()
        gw.wait(10)
        self.assertNotIn(CLAUDE_TOKEN, (self.tmp / "agw.log").read_text())
        self.assertNotIn(CLAUDE_TOKEN[13:], (self.tmp / "agw.log").read_text())
        # ADR 0041: each LLM call's access-log line carries its agent's tags
        lines = [json.loads(l) for l in (self.tmp / "agw.log").read_text().splitlines() if l.startswith("{")]
        calls = [l for l in lines if l.get("http.path") == "/v1/messages"]
        self.assertTrue(calls, (self.tmp / "agw.log").read_text())
        by_status = {(l.get("http.status"), str(l.get("tags"))) for l in calls}
        self.assertIn((200, str({"goal": "G-12", "task": "T-345"})), by_status, calls[0])
        self.assertIn((403, str({})), by_status, calls)


BROKER_TOOLS = [f"broker_{t}" for t in ("spawn", "run", "result", "status", "destroy", "send-in", "fetch-out", "notify")]


class McpCase(AgwCase):
    """ADR 0032: the rendered MCP listener in front of the real broker (bin/broker.py, with a stub trellis). Only
    the targets' addresses and the ports change, so this exercises the real keys, rules, header and timeout."""

    def serve(self, agents, profiles=PROFILES, tendril=None):
        """The broker (stub trellis answering from responses.json) behind the rendered MCP listener of the pinned
        gateway, for agents [(name, profile)]: (the gateway's port, the agents' keys, the gateway process).
        tendril (ADR 0039): None, no Tendril on the site; else the address (host, port) its target points at."""
        import test_broker   # its stub trellis and fresh-module loader; a module, so its tests don't run here
        cfg = yaml.safe_load(self.rendered(agents, profiles=profiles, tendril="tendril" if tendril else ""))
        keys = {k["metadata"]["user"]: k["key"] for k in cfg["mcp"]["policies"]["apiKey"]["keys"]}
        stub = self.tmp / "trellis"
        stub.write_text(test_broker.STUB)
        stub.chmod(0o755)
        (self.tmp / "calls").mkdir()
        (self.tmp / "responses.json").write_text(json.dumps({"status": {"stdout": '{"agents": []}\n'},
                                                             "run": {"stdout": "the answer\n"}}))
        mod = test_broker.load_broker()
        server = mod.Server(("127.0.0.1", 0), mod.Broker(str(self.tmp / "broker.db"),
                                                          trellis=(str(stub), str(self.tmp)), log=lambda **f: None))
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        mcp = cfg["mcp"]
        target, *rest = mcp["targets"]
        self.assertEqual(target["mcp"]["host"], "http://172.30.30.1:3100/mcp")
        target["mcp"]["host"] = f"http://127.0.0.1:{server.server_address[1]}/mcp"
        if tendril:
            t, = rest
            self.assertEqual(t["mcp"]["host"], "http://172.30.30.1:3101/mcp")
            t["mcp"]["host"] = f"http://{tendril[0]}:{tendril[1]}/mcp"
            t["policies"]["http"]["requestTimeout"] = "1s"   # 10s rendered: the stalled case, faster
        # A free port can be taken by a parallel test before the gateway binds it: the gateway then exits, and
        # gets new ports.
        for _ in range(3):
            mcp["port"] = port = free_port()
            test_cfg = {"config": {**{f"{k}Addr": f"127.0.0.1:{free_port()}" for k in ("admin", "readiness", "stats")},
                                   "logging": {"format": "json"}},
                        "mcp": mcp, "frontendPolicies": cfg["frontendPolicies"]}
            (self.tmp / "mcp.yaml").write_text(yaml.safe_dump(test_cfg))
            with open(self.tmp / "agw.log", "w") as log:
                gw = subprocess.Popen([BIN, "-f", str(self.tmp / "mcp.yaml")], cwd=self.tmp, stdout=log,
                                      stderr=subprocess.STDOUT, env={"PATH": "/usr/bin:/bin"})
            self.addCleanup(gw.wait, 10)
            self.addCleanup(gw.terminate)
            for _ in range(100):
                try:
                    with socket.create_connection(("127.0.0.1", port), timeout=0.2):
                        return port, keys, gw
                except OSError:
                    if gw.poll() is not None:
                        break
                    time.sleep(0.1)
        self.fail("the gateway didn't listen: " + (self.tmp / "agw.log").read_text())

    def client(self, port, keys):
        """rpc(method, params, key, **headers) -> (HTTP status, the JSON-RPC message or None): one request through
        the gateway, in key's session (initialize starts one); and init(key), which starts it."""
        sessions = {}   # key: the gateway's Mcp-Session-Id for it

        def rpc(method, params=None, key="aa", **headers):
            h = {"content-type": "application/json", "accept": "application/json, text/event-stream", **headers}
            if key:
                h["authorization"] = f"Bearer {keys[key]}"
                if key in sessions and method != "initialize":
                    h["mcp-session-id"] = sessions[key]
            msg = {"jsonrpc": "2.0", "method": method, "params": params or {}}
            if not method.startswith("notifications/"):
                msg["id"] = 1
            req = urllib.request.Request(f"http://127.0.0.1:{port}/mcp", data=json.dumps(msg).encode(), headers=h,
                                         method="POST")
            try:
                with urllib.request.urlopen(req, timeout=20) as r:
                    if r.headers["mcp-session-id"]:
                        sessions[key] = r.headers["mcp-session-id"]
                    data = r.read().decode()
            except urllib.error.HTTPError as e:
                return e.code, None
            if not data:
                return r.status, None
            if data.startswith(("data:", "event:")):   # the gateway may answer as an event stream
                data = next(l[5:] for l in data.splitlines() if l.startswith("data:"))
            return 200, json.loads(data)

        def init(key):
            status, _ = rpc("initialize", {"protocolVersion": "2025-06-18", "capabilities": {},
                                           "clientInfo": {"name": "t", "version": "0"}}, key)
            self.assertEqual(status, 200, (self.tmp / "agw.log").read_text())
            self.assertIn(key, sessions)
            self.assertEqual(rpc("notifications/initialized", key=key)[0], 202)

        return rpc, init



@unittest.skipUnless(BIN, "no agentgateway binary (tests/run.sh fetches it; offline or --offline: skipped)")
class BrokerRoute(McpCase):
    def test_broker_route(self):
        port, keys, gw = self.serve([("aa", "pi-web"), ("bb", "pi-claude")])
        rpc, init = self.client(port, keys)
        for key in keys:
            init(key)
        tools = rpc("tools/list")[1]["result"]["tools"]
        # ADR 0039: prefixMode always, so the names don't depend on whether the site has Tendril
        self.assertEqual(sorted(t["name"] for t in tools), sorted(BROKER_TOOLS))

        def call(name, args, key="aa", **headers):
            return rpc("tools/call", {"name": name, "arguments": args}, key, **headers)

        self.assertFalse(call("broker_status", {})[1]["result"]["isError"])
        # a client's own header is replaced by the gateway's, whatever its case or count
        call("broker_status", {}, key="bb", **{"x-trellis-agent": "aa", "X-Trellis-Agent": "operator"})
        job = json.loads(call("broker_run", {"agent": "aa-impl", "input": "task text"})[1]["result"]["content"][0]["text"])
        for _ in range(100):
            r = json.loads(call("broker_result", {"job": job["job"]})[1]["result"]["content"][0]["text"])
            if r["state"] != "running":
                break
            time.sleep(0.05)
        self.assertEqual((r["state"], r["output"]), ("done", "the answer\n"))
        calls = [json.loads(p.read_text()) for p in sorted((self.tmp / "calls").glob("*.json"))]
        self.assertEqual([c["argv"] for c in calls], [["--as", "aa", "status", "--json"],
                                                      ["--as", "bb", "status", "--json"],
                                                      ["--as", "aa", "run", "aa-impl"]])
        self.assertEqual(calls[2]["stdin"], "task text")
        n = len(calls)
        for name, args, want in (("no key", dict(key=None), 401),
                                 ("a wrong key", dict(key=None, authorization="Bearer " + token(7)), 401)):
            with self.subTest(name):
                self.assertEqual(rpc("tools/list", **args)[0], want)
        self.assertEqual(len(list((self.tmp / "calls").glob("*.json"))), n, "a refused request reached the broker")
        gw.terminate()
        gw.wait(10)
        self.assertIn('"tool_args":{"agent":"aa-impl","input":"task text"}', (self.tmp / "agw.log").read_text())

    def test_the_orchestrate_skill_waits_through_the_gateway(self):
        # ADR 0032 step 5: the skill's wait-job, with the mcp.json render.py writes for pi-lead (only its URL
        # pointed at this gateway), through the gateway's sessions and keys, to the broker.
        port, keys, _ = self.serve([("lead", "pi-lead")])
        tf = self.tmp / "lead.token"
        tf.write_text(keys["lead"] + "\n")
        mcp = subprocess.run(["python3", "-I", str(REPO / "bin" / "render.py"), "pi-mcp", str(PROFILES / "pi-lead.yaml"),
                              str(tf)], capture_output=True, text=True, check=True).stdout
        agent_dir = self.tmp / "pi-agent"
        agent_dir.mkdir()
        (agent_dir / "mcp.json").write_text(mcp.replace("http://gateway:3000/mcp", f"http://127.0.0.1:{port}/mcp"))
        req = urllib.request.Request(f"http://127.0.0.1:{port}/mcp", headers={
            "authorization": f"Bearer {keys['lead']}", "content-type": "application/json",
            "accept": "application/json, text/event-stream"}, method="POST", data=json.dumps(
                {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
                    "protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "t", "version": "0"}}}
            ).encode())
        with urllib.request.urlopen(req, timeout=20) as r:
            session = r.headers["mcp-session-id"]
        req.data = json.dumps({"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {
            "name": "broker_run", "arguments": {"agent": "lead-impl", "input": "task", "repo": "web"}}}).encode()
        req.add_header("mcp-session-id", session)
        with urllib.request.urlopen(req, timeout=20) as r:
            data = r.read().decode()
        data = next((l[5:] for l in data.splitlines() if l.startswith("data:")), data)
        job = json.loads(json.loads(data)["result"]["content"][0]["text"])["job"]
        script = REPO / "images" / "pi" / "skills" / "orchestrate" / "scripts" / "wait-job"
        p = subprocess.run([str(script), job, str(self.tmp / "job.out"), "--every", "0.05"], capture_output=True,
                           text=True, timeout=60, env={"PATH": "/usr/bin:/bin", "PI_CODING_AGENT_DIR": str(agent_dir)})
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertEqual(json.loads(p.stdout)["state"], "done")
        self.assertEqual((self.tmp / "job.out").read_text(), "the answer\n")
        calls = [json.loads(c.read_text())["argv"] for c in sorted((self.tmp / "calls").glob("*.json"))]
        self.assertEqual(calls, [["--as", "lead", "run", "lead-impl", "--in", "web"]])


@unittest.skipUnless(BIN, "no agentgateway binary (tests/run.sh fetches it; offline or --offline: skipped)")
class TendrilRoute(McpCase):
    """ADR 0039: Tendril as a second MCP target. A second bin/broker.py stands in for it: it is a real MCP server
    that trusts x-trellis-agent alone, as Tendril must, and its stub trellis records who called."""

    def setUp(self):
        super().setUp()
        profiles = self.tmp / "profiles"
        shutil.copytree(PROFILES, profiles)
        g = yaml.safe_load((PROFILES / "pi-web.yaml").read_text())
        g["grants"] = {"tendril": True}
        (profiles / "gardener.yaml").write_text(yaml.safe_dump(g))
        self.profiles = profiles
        self.agents = [("aa", "pi-web"), ("gg", "gardener")]

    def tendril(self):
        """A stand-in Tendril: its address, and its calls directory."""
        import test_broker
        d = self.tmp / "tendril"
        (d / "calls").mkdir(parents=True)
        (d / "responses.json").write_text(json.dumps({"status": {"stdout": '{"agents": []}\n'}}))
        stub = self.tmp / "trellis"   # serve() writes it too; the same script
        stub.write_text(test_broker.STUB)
        stub.chmod(0o755)
        mod = test_broker.load_broker()
        server = mod.Server(("127.0.0.1", 0), mod.Broker(str(d / "t.db"), trellis=(str(stub), str(d)),
                                                          log=lambda **f: None))
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return server.server_address, d / "calls"

    def names(self, rpc, key):
        return sorted(t["name"] for t in rpc("tools/list", key=key)[1]["result"]["tools"])

    def test_tendril_tools_reach_tendril_as_the_caller(self):
        addr, calls = self.tendril()
        port, keys, _ = self.serve(self.agents, self.profiles, tendril=addr)
        rpc, init = self.client(port, keys)
        init("aa")
        init("gg")
        tendril_tools = [t.replace("broker_", "tendril_") for t in BROKER_TOOLS]
        self.assertEqual(self.names(rpc, "gg"), sorted(BROKER_TOOLS + tendril_tools))
        self.assertEqual(self.names(rpc, "aa"), sorted(BROKER_TOOLS))   # no grants.tendril: none of its tools
        r = rpc("tools/call", {"name": "tendril_status", "arguments": {}}, "gg", **{"x-trellis-agent": "aa"})[1]
        self.assertFalse(r["result"]["isError"], r)
        status, r = rpc("tools/call", {"name": "tendril_status", "arguments": {}}, "aa")
        self.assertTrue(status != 200 or "error" in r or r["result"]["isError"], r)
        # one call reached Tendril, as gg whatever the client said; the broker's own calls stay the broker's
        self.assertEqual([json.loads(c.read_text())["argv"] for c in calls.glob("*.json")],
                         [["--as", "gg", "status", "--json"]])
        self.assertFalse(rpc("tools/call", {"name": "broker_status", "arguments": {}}, "gg")[1]["result"]["isError"])

    def test_tendril_down_leaves_the_broker(self):
        # failOpen: nothing listens on Tendril's port, and gg still connects and uses the broker
        port, keys, _ = self.serve(self.agents, self.profiles, tendril=("127.0.0.1", free_port()))
        rpc, init = self.client(port, keys)
        init("gg")
        self.assertEqual(self.names(rpc, "gg"), sorted(BROKER_TOOLS))
        self.assertFalse(rpc("tools/call", {"name": "broker_status", "arguments": {}}, "gg")[1]["result"]["isError"])

    def test_tendril_stalled_costs_its_timeout(self):
        # agentgateway#4652: a Tendril that accepts and never answers delays connecting by its requestTimeout
        # (1s here, 10s rendered), then is left out
        ls = socket.socket()
        ls.bind(("127.0.0.1", 0))
        ls.listen()
        self.addCleanup(ls.close)
        port, keys, _ = self.serve(self.agents, self.profiles, tendril=ls.getsockname())
        rpc, init = self.client(port, keys)
        t0 = time.monotonic()
        init("gg")
        self.assertEqual(self.names(rpc, "gg"), sorted(BROKER_TOOLS))
        self.assertLess(time.monotonic() - t0, 8)


class MockGitHub(BaseHTTPRequestHandler):
    """github.com and api.github.com in one: git smart HTTP through `git http-backend` over ROOT (bare repos),
    and for anything else a JSON echo, or, with fake_gh set, the orchestrate skill tests' stand-in for GitHub's
    REST API (test_orchestrate_skill.FAKE_GH, state in fake_gh). Records what reaches it (method, path,
    headers, repeats kept)."""
    root = None
    fake_gh = None
    seen = []

    def log_message(self, *a):
        pass

    def body(self):
        if self.headers.get("Transfer-Encoding") == "chunked":
            out = b""
            while (size := int(self.rfile.readline().strip(), 16)):
                out += self.rfile.read(size)
                self.rfile.readline()
            self.rfile.readline()
            return out
        return self.rfile.read(int(self.headers.get("Content-Length") or 0))

    def handle_any(self):
        body = self.body()
        MockGitHub.seen.append((self.command, self.path, self.headers.items()))
        path, _, query = self.path.partition("?")
        if path.endswith(("/info/refs", "/git-upload-pack", "/git-receive-pack")):
            env = {"GIT_PROJECT_ROOT": str(self.root), "GIT_HTTP_EXPORT_ALL": "1", "PATH_INFO": path,
                   "QUERY_STRING": query, "REQUEST_METHOD": self.command, "REMOTE_USER": "app",
                   "CONTENT_TYPE": self.headers.get("Content-Type", ""), "PATH": "/usr/bin:/bin",
                   "HTTP_CONTENT_ENCODING": self.headers.get("Content-Encoding", ""),
                   "GIT_PROTOCOL": self.headers.get("Git-Protocol", ""), "GIT_CONFIG_NOSYSTEM": "1",
                   "HOME": str(self.root)}
            out = subprocess.run(["git", "http-backend"], input=body, env=env, capture_output=True).stdout
            head, _, out = out.partition(b"\r\n\r\n")
            status, headers = 200, []
            for line in head.decode().split("\r\n"):
                k, _, v = line.partition(":")
                if k.lower() == "status":
                    status = int(v.split()[0])
                else:
                    headers.append((k, v.strip()))
        elif self.fake_gh:
            p = subprocess.run([sys.executable, "-I", str(self.fake_gh / "fake-gh"), "api", "-X", self.command,
                                self.path.lstrip("/"), *(["--input", "-"] if body else [])], input=body,
                               env={"FAKE_GH": str(self.fake_gh), "PATH": "/usr/bin:/bin"}, capture_output=True)
            code = re.search(r"[(]HTTP ([0-9]{3})[)]", p.stderr.decode())
            status, headers, out = int(code[1]) if p.returncode else 200, [("Content-Type", "application/json")], p.stdout
        else:
            status, headers = 200, [("Content-Type", "application/json")]
            out = json.dumps({"method": self.command, "path": self.path}).encode()
        self.send_response(status)
        for k, v in headers:
            self.send_header(k, v)
        self.send_header("Content-Length", str(len(out)))
        self.end_headers()
        self.wfile.write(out)

    do_GET = do_POST = do_PUT = do_PATCH = do_DELETE = handle_any


@unittest.skipUnless(BIN, "no agentgateway binary (tests/run.sh fetches it; offline or --offline: skipped)")
class GitHubRoute(AgwCase):
    """ADR 0032 step 4: the rendered GitHub listener and routes, run natively against a mock GitHub, with the
    certificate trellis makes. The listener's port and the backends change (the mock, without TLS); the keys,
    rules, rewrites and credential files are as rendered. Then real git, configured as trellis configures an
    agent (github.sh GITHUB_AGENT_FLAGS)."""

    def setUp(self):
        super().setUp()
        profiles = self.tmp / "profiles"
        shutil.copytree(PROFILES, profiles)
        base = yaml.safe_load((PROFILES / "pi-web.yaml").read_text())
        for level in ("read", "push"):
            (profiles / f"g-{level}.yaml").write_text(yaml.safe_dump({**base, "grants": {"git": {"pergola": level}}}))
        # lead: pi-lead, merge on trellis; none: no git grant
        cfg = yaml.safe_load(self.rendered([("r", "g-read"), ("p", "g-push"), ("lead", "pi-lead"), ("none", "pi-web")],
                                           profiles=profiles))
        self.root = self.tmp / "repos"
        for repo in ("pergola", "other", "pergolax"):
            subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(self.root / "acme" / f"{repo}.git")], check=True)
        seed = self.tmp / "seed"
        git = ["git", "-c", "user.name=t", "-c", "user.email=t@t", "-C", str(seed)]
        subprocess.run(["git", "init", "-q", "-b", "main", str(seed)], check=True)
        (seed / "README").write_text("hello\n")
        subprocess.run(git + ["add", "README"], check=True)
        subprocess.run(git + ["commit", "-qm", "seed"], check=True)
        for repo in ("pergola", "other"):
            subprocess.run(git + ["push", "-q", str(self.root / "acme" / f"{repo}.git"), "main"], check=True)
        MockGitHub.root, MockGitHub.seen = self.root, []
        mock = ThreadingHTTPServer(("127.0.0.1", 0), MockGitHub)
        threading.Thread(target=mock.serve_forever, daemon=True).start()
        self.addCleanup(mock.server_close)
        self.addCleanup(mock.shutdown)
        listener = cfg["gateways"]["github"]
        listener["port"] = self.port = free_port()
        routes = [r for r in cfg["routes"] if r["gateways"] == ["github"]]
        self.assertEqual([r["name"] for r in routes], ["github-git", "github-api"])
        for r in routes:
            self.assertEqual(r["backends"][0]["policies"], {"backendTLS": {}})
            r["backends"] = [{"host": f"127.0.0.1:{mock.server_address[1]}"}]
        test_cfg = {"config": {**{f"{k}Addr": f"127.0.0.1:{free_port()}" for k in ("admin", "readiness", "stats")},
                               "logging": {"format": "json"}},
                    "gateways": {"github": listener}, "routes": routes, "frontendPolicies": cfg["frontendPolicies"]}
        (self.tmp / "github.yaml").write_text(yaml.safe_dump(test_cfg))
        self.log = self.tmp / "agw.log"
        log = open(self.log, "w")
        self.addCleanup(log.close)
        self.gw = subprocess.Popen([BIN, "-f", str(self.tmp / "github.yaml")], cwd=self.tmp, stdout=log,
                                   stderr=subprocess.STDOUT, env={"PATH": "/usr/bin:/bin"})
        self.addCleanup(self.gw.wait, 10)
        self.addCleanup(self.gw.terminate)
        self.ctx = ssl.create_default_context(cafile=str(self.tls / "ca" / "gateway-ca.pem"))
        for _ in range(100):
            try:
                with socket.create_connection(("127.0.0.1", self.port), timeout=0.2):
                    break
            except OSError:
                time.sleep(0.1)
        else:
            self.fail("the gateway didn't listen: " + self.log.read_text())

    def request(self, method, path, agent=None, scheme="token", host="gateway"):
        """The status of one request to the gateway as `host` (TLS name and Host), with agent's token in the form
        gh (token) or git (basic) sends it."""
        conn = http.client.HTTPSConnection("127.0.0.1", self.port, context=self.ctx, timeout=10)
        conn.sock = self.ctx.wrap_socket(socket.create_connection(("127.0.0.1", self.port), timeout=10),
                                         server_hostname=host)
        headers = {"host": f"{host}:{self.port}"}
        if agent:
            t = self.tokens[agent]
            headers["authorization"] = {"token": f"token {t}", "bearer": f"Bearer {t}", "basic": "Basic " +
                                        base64.b64encode(f"x-access-token:{t}".encode()).decode()}[scheme]
        conn.request(method, path, body=b"{}" if method in ("POST", "PUT", "PATCH") else None, headers=headers)
        status = conn.getresponse().status
        conn.close()
        return status

    def test_levels(self):
        refs = "/acme/pergola.git/info/refs?service=git-"
        api = "/api/v3/repos/acme/pergola"
        cases = [
            # who, method, path, status
            (None, "GET", refs + "upload-pack", 401),
            ("none", "GET", refs + "upload-pack", 401),          # no git grant: no key here
            ("none", "GET", api, 401),
            ("r", "GET", refs + "upload-pack", 200),
            ("r", "GET", "/acme/pergola/info/refs?service=git-upload-pack", 200),
            ("r", "GET", "/api/v3/repos/ACME/Pergola", 200),   # GitHub ignores case
            ("r", "GET", refs + "receive-pack", 403),
            ("r", "GET", refs + "receive-pack&x=?service=git-upload-pack", 403),
            ("r", "POST", "/acme/pergola.git/git-receive-pack", 403),
            ("r", "GET", "/acme/other.git/info/refs?service=git-upload-pack", 403),
            ("r", "GET", "/acme/pergolax.git/info/refs?service=git-upload-pack", 403),
            ("r", "GET", api, 200),
            ("r", "GET", api + "/pulls?state=open", 200),
            ("r", "GET", "/api/v3/user", 200),
            ("r", "GET", "/api/v3/rate_limit", 200),
            ("r", "GET", "/api/v3/meta", 200),
            ("r", "GET", "/api/v3/repos/acme/other", 403),
            ("r", "GET", "/api/v3/repos/acme/pergolax", 403),
            ("r", "GET", api + "/../../acme/other", 403),        # dot segments, sent as they are
            ("r", "GET", api + "/%2e%2e/%2e%2e/acme/other", 403),
            ("r", "GET", api + "/..%2f..%2facme/other", 403),
            ("r", "GET", api + "/\\..\\other", 403),
            ("r", "GET", "/api/v3/user/repos", 403),
            ("r", "POST", api + "/pulls", 403),
            ("r", "POST", "/api/graphql", 403),
            ("r", "GET", "/api/graphql", 403),
            ("p", "GET", refs + "receive-pack", 200),
            ("p", "POST", api + "/pulls", 200),
            ("p", "PATCH", api + "/pulls/12", 200),
            ("p", "POST", api + "/issues/12/comments", 200),
            ("p", "POST", api + "/pulls/12/comments", 200),
            ("p", "PATCH", api + "/issues/comments/7", 200),
            ("p", "PUT", api + "/pulls/12/merge", 403),
            ("p", "DELETE", api + "/git/refs/heads/main", 403),
            ("p", "PATCH", api, 403),                            # repo settings
            ("p", "POST", "/api/v3/repos/acme/other/pulls", 403),
            ("p", "POST", api + "/pulls/12/merge", 403),
            ("lead", "PUT", api + "/pulls/12/merge", 200),
            ("lead", "PUT", "/api/v3/repos/acme/other/pulls/12/merge", 403),
            ("lead", "PUT", api + "/pulls/x/merge", 403),
            ("lead", "DELETE", api, 403),
            ("lead", "PUT", api + "/collaborators/someone", 403),
        ]
        for who, method, path, want in cases:
            for scheme in ("token", "basic", "bearer") if who == "r" and want == 200 else ("token",):
                with self.subTest(who=who, method=method, path=path, scheme=scheme):
                    n = len(MockGitHub.seen)
                    self.assertEqual(self.request(method, path, who, scheme), want)
                    self.assertEqual(len(MockGitHub.seen), n + (want == 200), "a refused request reached GitHub")
        # What GitHub saw: the gateway's credential alone (one Authorization), the real host, REST without
        # /api/v3, and no agent token anywhere.
        basic = "Basic " + base64.b64encode(f"x-access-token:{GITHUB_TOKEN}".encode()).decode()
        agent_values = {t for t in self.tokens.values()} | {base64.b64encode(f"x-access-token:{t}".encode()).decode()
                                                            for t in self.tokens.values()}
        for method, path, headers in MockGitHub.seen:
            with self.subTest(seen=(method, path)):
                auth = [v for k, v in headers if k.lower() == "authorization"]
                host = [v for k, v in headers if k.lower() == "host"]
                if path.startswith("/api/") or "/info/refs" not in path and "/git-" not in path:
                    self.assertEqual((auth, host), ([f"Bearer {GITHUB_TOKEN}"], ["api.github.com"]))
                    self.assertFalse(path.startswith("/api/v3/"))
                else:
                    self.assertEqual((auth, host), ([basic], ["github.com"]))
                self.assertFalse([v for _, v in headers if any(a in v for a in agent_values)])
        self.assertIn(("GET", "/repos/acme/pergola/pulls?state=open"), [(m, p) for m, p, _ in MockGitHub.seen])
        # a new token takes effect without a restart (trellis github-token)
        new = "ghs_" + "N-n.N" * 77
        (self.github / "api_token").write_text(new)
        for _ in range(50):
            self.assertEqual(self.request("GET", "/api/v3/meta", "r"), 200)
            if [v for k, v in MockGitHub.seen[-1][2] if k.lower() == "authorization"] == [f"Bearer {new}"]:
                break
            time.sleep(0.1)
        else:
            self.fail("the gateway didn't reload the token file")
        self.gw.terminate()
        self.gw.wait(10)
        log = self.log.read_text()
        self.assertTrue('"agentgateway.user":"lead"' in log, "the access log names the agent")
        for secret in agent_values | {GITHUB_TOKEN, new, basic[6:]}:
            self.assertFalse(secret in log, "a token in the gateway's log")

    def test_tls(self):
        # The certificate trellis makes: for `gateway` only, from a CA name-constrained to gateway whose key
        # isn't kept; agents trust the CA (an OpenSSL hash link, for SSL_CERT_DIR).
        ca = self.tls / "ca" / "gateway-ca.pem"
        ext = subprocess.run(["openssl", "x509", "-noout", "-ext", "nameConstraints,basicConstraints,keyUsage",
                              "-in", str(ca)], capture_output=True, text=True, check=True).stdout
        self.assertRegex(ext, r"Name Constraints: critical\n\s+Permitted:\n\s+DNS:gateway\n")
        self.assertRegex(ext, r"Basic Constraints: critical\n\s+CA:TRUE, pathlen:0")
        self.assertRegex(ext, r"Key Usage: critical\n\s+Certificate Sign\n")
        leaf = subprocess.run(["openssl", "x509", "-noout", "-ext", "subjectAltName", "-in", str(self.tls / "gateway.crt")],
                              capture_output=True, text=True, check=True).stdout
        self.assertRegex(leaf, r"DNS:gateway\n?$")
        self.assertEqual(sorted(p.name for p in self.tls.rglob("*")),
                         sorted(["ca", "gateway-ca.pem", "gateway.crt", "gateway.key",
                                 subprocess.run(["openssl", "x509", "-hash", "-noout", "-in", str(ca)],
                                                capture_output=True, text=True, check=True).stdout.strip() + ".0"]))
        self.assertEqual([p for p in self.tls.rglob("*") if "PRIVATE KEY" in (p.read_text() if p.is_file() else "")],
                         [self.tls / "gateway.key"])
        self.assertEqual((self.tls / "gateway.key").stat().st_mode & 0o777, 0o600)
        # the leaf key is the leaf's, not the CA's
        pub = lambda *a: subprocess.run(["openssl", *a, "-pubout"], capture_output=True, text=True, check=True).stdout
        self.assertEqual(pub("pkey", "-in", str(self.tls / "gateway.key")),
                         subprocess.run(["openssl", "x509", "-noout", "-pubkey", "-in", str(self.tls / "gateway.crt")],
                                        capture_output=True, text=True, check=True).stdout)
        self.assertEqual(self.request("GET", "/api/v3/meta", "r"), 200)
        with self.assertRaises(ssl.SSLCertVerificationError):
            self.request("GET", "/api/v3/meta", "r", host="github.com")
        # idempotent: a second run keeps them
        before = (self.tls / "gateway.crt").read_bytes()
        gateway_tls(self.tmp)
        self.assertEqual((self.tls / "gateway.crt").read_bytes(), before)

    def agent_env(self, agent):
        """The environment trellis gives an agent with a git grant (gh's and git's), pointed at this gateway."""
        out = subprocess.run(["bash", "-c", 'set -euo pipefail; die() { echo "$*" >&2; exit 1; }; GW_DIR=$1; '
                              'SECRETS=/nonexistent; source "$2"; github_agent_env "$3"; '
                              'printf "%s\\n" "${GITHUB_AGENT_FLAGS[@]}"; '
                              'printf "GH_ENTERPRISE_TOKEN=%s\\nGIT_CONFIG_VALUE_2=%s\\n" "$GH_ENTERPRISE_TOKEN" "$GIT_CONFIG_VALUE_2"',
                              "_", str(self.tmp), str(REPO / "lib" / "trellis" / "github.sh"),
                              str(self.tmp / "agents" / agent / "token")], capture_output=True, text=True, check=True).stdout
        env = {"PATH": "/usr/bin:/bin", "HOME": str(self.tmp / "home"), "GIT_TERMINAL_PROMPT": "0",
               "GIT_CONFIG_NOSYSTEM": "1"}
        lines = out.splitlines()
        mounts = [lines[i + 1] for i, l in enumerate(lines) if l == "-v"]
        self.assertEqual(mounts, [f"{self.tls}/ca:/etc/trellis/gateway-ca:ro"])
        for line in lines:
            k, eq, v = line.partition("=")
            if eq and re.fullmatch(r"[A-Z_0-9]+", k):
                env[k] = (v.replace("/etc/trellis/gateway-ca", str(self.tls / "ca"))
                          .replace("gateway:4200", f"gateway:{self.port}"))
        self.assertEqual(env["GH_HOST"], f"gateway:{self.port}")
        self.assertEqual(env["GH_ENTERPRISE_TOKEN"], self.tokens[agent])
        # the one addition for the test: `gateway` is this host
        n = int(env["GIT_CONFIG_COUNT"])
        env.update({"GIT_CONFIG_COUNT": str(n + 1), f"GIT_CONFIG_KEY_{n}": "http.curloptResolve",
                    f"GIT_CONFIG_VALUE_{n}": f"gateway:{self.port}:127.0.0.1"})
        return env

    def agent_git(self, agent):
        env = self.agent_env(agent)
        return lambda *args, **kw: subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *args], env=env,
                                                  capture_output=True, text=True, timeout=60, **kw)

    def test_git(self):
        (self.tmp / "home").mkdir()
        url = "https://github.com/acme/pergola.git"
        r, p = self.agent_git("r"), self.agent_git("p")
        c = r("clone", "-q", url, str(self.tmp / "r"))
        self.assertEqual(c.returncode, 0, c.stderr + self.log.read_text()[-2000:])
        self.assertEqual((self.tmp / "r" / "README").read_text(), "hello\n")
        c = r("clone", "-q", "https://github.com/acme/other.git", str(self.tmp / "o"))
        self.assertNotEqual(c.returncode, 0)
        self.assertIn("403", c.stderr)
        (self.tmp / "r" / "f").write_text("x\n")
        r("-C", str(self.tmp / "r"), "add", "f", check=True)
        r("-C", str(self.tmp / "r"), "commit", "-qm", "f", check=True)
        c = r("-C", str(self.tmp / "r"), "push", "-q", "origin", "HEAD:refs/heads/agents/r")
        self.assertNotEqual(c.returncode, 0)
        self.assertIn("403", c.stderr)
        c = p("clone", "-q", url, str(self.tmp / "p"))
        self.assertEqual(c.returncode, 0, c.stderr)
        (self.tmp / "p" / "g").write_text("y\n")
        p("-C", str(self.tmp / "p"), "add", "g", check=True)
        p("-C", str(self.tmp / "p"), "commit", "-qm", "g", check=True)
        c = p("-C", str(self.tmp / "p"), "push", "-q", "origin", "HEAD:refs/heads/agents/p")
        self.assertEqual(c.returncode, 0, c.stderr)
        heads = subprocess.run(["git", "-C", str(self.root / "acme" / "pergola.git"), "for-each-ref",
                                "--format=%(refname)"], capture_output=True, text=True, check=True).stdout.split()
        self.assertEqual(sorted(heads), ["refs/heads/agents/p", "refs/heads/main"])

    @unittest.skipUnless(GH_BIN, "no gh binary (tests/run.sh fetches the pinned one; offline or --offline: skipped)")
    def test_land(self):
        # ADR 0032 step 5's land script, as pi-lead runs it: real git and the pi image's gh, in trellis's
        # environment, through this gateway (GitHub's REST side is the skill tests' stand-in). gh can't be
        # told `gateway` is this host, so both go through a CONNECT proxy that knows only that name.
        import test_orchestrate_skill
        fake = self.tmp / "fake-gh-state"
        fake.mkdir()
        (fake / "fake-gh").write_text(test_orchestrate_skill.FAKE_GH)
        (fake / "state.json").write_text(json.dumps({
            "repo": "acme/pergola", "default_branch": "main", "remote": str(self.root / "acme" / "pergola.git"),
            "pulls": [], "mergeable": ["blocked", "clean"]}))
        MockGitHub.fake_gh = fake
        self.addCleanup(setattr, MockGitHub, "fake_gh", None)
        proxied = []

        def tunnel(c):
            with c:
                req = c.recv(4096)
                target = req.split()[1].decode()
                proxied.append(target)
                if target != f"gateway:{self.port}":
                    c.sendall(b"HTTP/1.1 403 Forbidden\r\n\r\n")
                    return
                with socket.create_connection(("127.0.0.1", self.port)) as up:
                    c.sendall(b"HTTP/1.1 200 Connection established\r\n\r\n")
                    t = threading.Thread(target=pump, args=(up, c), daemon=True)
                    t.start()
                    pump(c, up)
                    t.join(10)

        def pump(a, b):
            try:
                while (d := a.recv(65536)):
                    b.sendall(d)
            except OSError:
                pass
            for x in (a, b):
                try:
                    x.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass

        def serve(srv):
            while True:
                try:
                    conn = srv.accept()[0]
                except OSError:   # closed at cleanup
                    return
                threading.Thread(target=tunnel, args=(conn,), daemon=True).start()

        proxy = socket.create_server(("127.0.0.1", 0))
        self.addCleanup(proxy.close)
        threading.Thread(target=serve, args=(proxy,), daemon=True).start()
        bindir = self.tmp / "ghbin"
        bindir.mkdir()
        (bindir / "gh").symlink_to(GH_BIN)
        (self.tmp / "home").mkdir()
        env = {**self.agent_env("lead"), "PATH": f"{bindir}:/usr/bin:/bin",
               "HTTPS_PROXY": f"http://127.0.0.1:{proxy.getsockname()[1]}",
               "GH_NO_UPDATE_NOTIFIER": "1", "GH_TELEMETRY": "0", "GH_PROMPT_DISABLED": "1",   # as the pi image
               "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t"}
        work = self.tmp / "work"
        git = lambda *a: subprocess.run(["git", *a], cwd=self.tmp, env=env, capture_output=True, text=True, timeout=60)
        c = git("clone", "-q", "https://github.com/acme/pergola", str(work))
        self.assertEqual(c.returncode, 0, c.stderr + self.log.read_text()[-2000:])
        git("-C", str(work), "commit", "-q", "--allow-empty", "-m", "the change")
        sha = git("-C", str(work), "rev-parse", "HEAD").stdout.strip()
        (self.tmp / "title").write_text("Fix the thing\n")
        (self.tmp / "body").write_text("    the issue\n")
        branch = "agents/lead/fix-the-thing"
        p = subprocess.run([str(REPO / "images" / "pi" / "skills" / "orchestrate" / "scripts" / "land"), "merge",
                            "acme/pergola", branch, sha, str(self.tmp / "title"), str(self.tmp / "body"),
                            "--every", "0", "--max", "30"], cwd=work, env=env, capture_output=True, text=True, timeout=120)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr + self.log.read_text()[-3000:])
        self.assertEqual(json.loads(p.stdout)["outcome"], "merged")
        head = subprocess.run(["git", "-C", str(self.root / "acme" / "pergola.git"), "rev-parse", branch],
                              capture_output=True, text=True).stdout.strip()
        self.assertEqual(head, sha)
        calls = [json.loads(l) for l in (fake / "calls.jsonl").read_text().splitlines()]
        self.assertEqual([(c["method"], c["path"].split("?")[0]) for c in calls], [
            ("GET", "repos/acme/pergola/pulls"), ("GET", "repos/acme/pergola"),
            ("POST", "repos/acme/pergola/pulls"), ("GET", "repos/acme/pergola/pulls/1"),
            ("GET", "repos/acme/pergola/pulls/1"), ("PUT", "repos/acme/pergola/pulls/1/merge")])
        self.assertEqual(calls[-1]["body"], {"sha": sha})
        # every request reached "GitHub" with the gateway's credential, none with the agent's
        rest = [h for m, path, h in MockGitHub.seen if path.startswith("/repos/")]
        self.assertEqual(len(rest), 6)
        for h in rest:
            self.assertEqual([v for k, v in h if k.lower() == "authorization"], [f"Bearer {GITHUB_TOKEN}"])
        self.assertEqual(set(proxied), {f"gateway:{self.port}"}, "gh or git tried another host")


if __name__ == "__main__":
    unittest.main()
