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

BIN = os.environ.get("AGENTGATEWAY_BIN", "")
CHAT_ID = "123456789"
MCP_SUBNET = "172.30.30.0/24"
CLAUDE_TOKEN = "sk-ant-oat01-" + "R" * 60   # the operator's token, as the gateway reads it from its file
PLACEHOLDER = "sk-ant-oat01-agentplane-placeholder-not-a-token"   # images/pi/Dockerfile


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
        self.claude = self.tmp / "claude_oauth_token"
        self.claude.write_text(CLAUDE_TOKEN)

    def rendered(self, agents, raw=False, claude="yes"):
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
                            str(self.tmp / "notify_key"), CHAT_ID, claude, MCP_SUBNET],
                           capture_output=True, text=True, check=True)
        # Secret files the gateway reads at load time; /run/secrets doesn't exist here.
        text = (p.stdout.replace("/run/secrets/opencode_go_api_key", str(self.key))
                .replace("/run/secrets/claude_oauth_token", str(self.claude)))
        code = [l for l in text.splitlines() if not l.lstrip().startswith("#")]
        self.assertFalse([l for l in code if "/run/secrets/" in l], "a new secret file: give the test a fake one")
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

    def test_without_claude_token(self):
        # ADR 0034: no token file, no auth on the claude-* route (and no key allowed it); still valid
        p = self.validate(self.rendered([("a", "pi-claude")], claude="no"))
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)

    def test_missing_token_file_is_refused(self):
        # why render.py must say "no" when agentctl mounts nothing: the gateway refuses a missing file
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
        cfg = yaml.safe_load(self.rendered([("cl", "pi-claude"), ("go", "pi-web")]))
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
                    "llm": llm}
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
                h["x-agentplane-token"] = keys[key]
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
        self.assertIsNone(headers["x-agentplane-token"])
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


@unittest.skipUnless(BIN, "no agentgateway binary (tests/run.sh fetches it; offline or --offline: skipped)")
class BrokerRoute(AgwCase):
    """ADR 0032: the rendered MCP listener in front of the real broker (bin/broker.py, with a stub agentctl). Only
    the target's address and the ports change, so this exercises the real keys, rules, header and timeout."""

    def serve(self, agents):
        """The broker (stub agentctl answering from responses.json) behind the rendered MCP listener of the pinned
        gateway, for agents [(name, profile)]: (the gateway's port, the agents' keys, the gateway process)."""
        import test_broker   # its stub agentctl and fresh-module loader; a module, so its tests don't run here
        cfg = yaml.safe_load(self.rendered(agents))
        keys = {k["metadata"]["user"]: k["key"] for k in cfg["mcp"]["policies"]["apiKey"]["keys"]}
        stub = self.tmp / "agentctl"
        stub.write_text(test_broker.STUB)
        stub.chmod(0o755)
        (self.tmp / "calls").mkdir()
        (self.tmp / "responses.json").write_text(json.dumps({"status": {"stdout": '{"agents": []}\n'},
                                                             "run": {"stdout": "the answer\n"}}))
        mod = test_broker.load_broker()
        server = mod.Server(("127.0.0.1", 0), mod.Broker(str(self.tmp / "broker.db"),
                                                          agentctl=(str(stub), str(self.tmp)), log=lambda **f: None))
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        mcp = cfg["mcp"]
        target, = mcp["targets"]
        self.assertEqual(target["mcp"]["host"], "http://172.30.30.1:3100/mcp")
        target["mcp"]["host"] = f"http://127.0.0.1:{server.server_address[1]}/mcp"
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

    def test_broker_route(self):
        port, keys, gw = self.serve([("aa", "pi-web"), ("bb", "pi-claude")])
        sessions = {}   # key: the gateway's Mcp-Session-Id for it

        def rpc(method, params=None, key="aa", **headers):
            """(HTTP status, the JSON-RPC message or None) of one request through the gateway, in key's session
            (initialize starts one)."""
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

        for key in keys:
            status, msg = rpc("initialize", {"protocolVersion": "2025-06-18", "capabilities": {},
                                             "clientInfo": {"name": "t", "version": "0"}}, key)
            self.assertEqual(status, 200, (self.tmp / "agw.log").read_text())
            self.assertIn(key, sessions)
            self.assertEqual(rpc("notifications/initialized", key=key)[0], 202)
        tools = rpc("tools/list")[1]["result"]["tools"]
        self.assertEqual(sorted(t["name"] for t in tools),
                         sorted(["spawn", "run", "result", "status", "destroy", "send-in", "fetch-out", "notify"]))

        def call(name, args, key="aa", **headers):
            return rpc("tools/call", {"name": name, "arguments": args}, key, **headers)

        self.assertFalse(call("status", {})[1]["result"]["isError"])
        # a client's own header is replaced by the gateway's, whatever its case or count
        call("status", {}, key="bb", **{"x-agentplane-agent": "aa", "X-Agentplane-Agent": "operator"})
        job = json.loads(call("run", {"agent": "aa-impl", "input": "task text"})[1]["result"]["content"][0]["text"])
        for _ in range(100):
            r = json.loads(call("result", {"job": job["job"]})[1]["result"]["content"][0]["text"])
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
            "name": "run", "arguments": {"agent": "lead-impl", "input": "task", "repo": "web"}}}).encode()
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


if __name__ == "__main__":
    unittest.main()
