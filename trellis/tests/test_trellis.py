"""trellis under stub docker/systemctl/sudo (ADR 0022): hardening flags, secrets, names, lifecycle, reload."""
import base64
import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
import time
import unittest
from pathlib import Path

import yaml

from support import REPO, SITE_ENV, STUB_PATH, STUBS, TrellisEnv, run_pty

HARDENING = [["--runtime=runsc"], ["--read-only"], ["--cap-drop", "ALL"], ["--security-opt", "no-new-privileges"]]
LIMITS = ("--user", "--memory", "--pids-limit")
AGENT_UID = "10001:10001"
PROFILE_LIMITS = {"pi-web": ("1g", "512"), "pi-sealed": ("1g", "512"), "pi-claude": ("2g", "1024"),
                  "pi-lead": ("2g", "1024"), "web": ("1g", "256")}
STATE = "/home/pi/.pi/agent"   # a pi agent's state volume (PI_CODING_AGENT_DIR)


def has_seq(argv, seq):
    return any(argv[i:i + len(seq)] == seq for i in range(len(argv)))


def opt(argv, name):
    """Values of every `name VALUE` pair in argv."""
    return [argv[i + 1] for i, a in enumerate(argv[:-1]) if a == name]


def parse_sudoers():
    """The commands host/sudoers.d/trellis lets trellis run as root: (exact argv strings, regexes)."""
    text = (REPO / "host" / "sudoers.d" / "trellis").read_text().replace("\\\n", " ")
    exact, regexes = set(), []
    for line in text.splitlines():
        if not line.startswith("trellis ALL=(root) NOPASSWD:"):
            continue
        for cmd in line.split("NOPASSWD:", 1)[1].split(","):
            cmd = " ".join(cmd.split())
            prog, _, args = cmd.partition(" ")
            if args.startswith("^"):
                regexes.append((prog, re.compile(args)))
            else:
                exact.add(cmd)
    return exact, regexes


class TrellisCase(unittest.TestCase):
    def setUp(self):
        self.ap = TrellisEnv()
        self.addCleanup(self.ap.cleanup)
        self.sudoers = parse_sudoers()

    def tearDown(self):
        # Checked after every test, whatever it did.
        self.assert_invariants()

    # ------------------------------------------------------------ invariants over every recorded call
    def assert_invariants(self):
        secrets = self.ap.secret_values()
        self.assertTrue(len(secrets) >= 3)
        cfg = self.ap.gw_dir / "config.yaml"
        if cfg.exists():   # the gateway reads the Claude token from its file, never from its config
            self.assertNotIn(self.ap.claude, cfg.read_text())
        for c in self.ap.calls():
            joined = "\0".join(c.argv)
            for s in secrets:
                self.assertNotIn(s, joined, f"a secret value appears in the argv of {c.prog} (call {c.seq})")
            # ADR 0034: no container gets a Claude token from trellis, by any name, not even the placeholder
            # (the pi image sets that); the gateway reads the real one from its mount
            self.assertNotIn("CLAUDE_CODE_OAUTH_TOKEN", c.env, c)
            self.assertNotIn("sk-ant-oat01-", joined + "\0".join(c.env.values()), c)
            if c.prog == "sudo":
                self.assert_sudo_allowed(c)
            if c.prog != "docker":
                continue
            self.assert_nothing_forbidden(c.argv, c)
            if c.args[:1] in (["create"], ["run"]):
                self.assert_no_secret_mounts(c.argv, c)
                for flag in HARDENING:
                    self.assertTrue(has_seq(c.argv, flag), f"{flag} missing from {c}")
                self.assertTrue(opt(c.argv, "--user"), f"--user missing from {c}")
            if c.args[:1] == ["create"]:
                for flag in LIMITS:
                    self.assertTrue(opt(c.argv, flag), f"{flag} missing from {c}")
                self.assertNotIn("0", [u.split(":")[0] for u in opt(c.argv, "--user")], c)
                self.assertNotIn("root", opt(c.argv, "--user"), c)
            if c.args[:1] == ["run"]:
                self.assertIn("--rm", c.argv, c)
                self.assertEqual(opt(c.argv, "--network"), ["none"], c)
                # Helper and check containers are limited too (ADR 0031).
                for flag in ("--memory", "--memory-swap", "--pids-limit"):
                    self.assertTrue(opt(c.argv, flag), f"{flag} missing from {c}")

    def assert_nothing_forbidden(self, argv, c):
        """No socket, privilege, capability, device or namespace that trellis never passes. `--x=y` is read
        as `--x y`, as docker reads it."""
        self.assertNotIn("docker.sock", "\0".join(argv), c)
        argv = [part for a in argv for part in (a.split("=", 1) if a.startswith("--") else [a])]
        self.assertNotIn("--privileged", argv, c)
        for bad in ("--cap-add", "--security-opt", "--device", "--pid", "--ipc", "--userns", "--net", "--network"):
            for v in opt(argv, bad):
                if bad == "--cap-add":
                    self.assertEqual(v, "CHOWN", c)       # only agent_chown's helper
                elif bad == "--security-opt":
                    self.assertEqual(v, "no-new-privileges", c)
                elif bad in ("--network", "--net"):
                    self.assertNotIn(v, ("host",), c)
                    self.assertFalse(v.startswith("container:"), c)
                else:
                    self.fail(f"unexpected {bad} in {c}")

    def assert_no_secret_mounts(self, argv, c):
        """Only the gateway's containers get anything from the secrets directory, the Claude token included
        (ADR 0034), so no other container may name a path under it, in any form (-v, --volume=, --mount
        source=...)."""
        if any(a.startswith("trellis/gateway:") for a in argv):
            return
        secrets_dir = str(self.ap.etc / "secrets")
        for a in argv:
            self.assertNotIn(secrets_dir, a, f"a path under the secrets directory in {c}")

    def assert_sudo_allowed(self, c):
        args = c.args
        self.assertEqual(args[:1], ["-n"], f"sudo without -n: {c}")
        cmd = " ".join(args[1:])
        exact, regexes = self.sudoers
        ok = cmd in exact or any(cmd.startswith(prog + " ") and rx.fullmatch(cmd[len(prog) + 1:])
                                 for prog, rx in regexes)
        self.assertTrue(ok, f"sudo command not allowed by host/sudoers.d/trellis: {cmd}")

    # ------------------------------------------------------------ helpers
    def up(self):
        self.ap.run("up", check=True)

    def spawn(self, profile, name=None):
        args = ["spawn", profile] + ([name] if name else [])
        return self.ap.run(*args, check=True)

    def creates(self, name, since=0):
        # The gateway's container is created as tr-gateway-next, then renamed (review F6).
        want = "tr-gateway-next" if name == "tr-gateway" else name
        return [c for c in self.ap.docker("create", since) if opt(c.argv, "--name") == [want]]

    def gateway_keys(self):
        cfg = yaml.safe_load((self.ap.gw_dir / "config.yaml").read_text())
        return {k["metadata"]["name"]: k for k in cfg["llm"]["policies"]["apiKey"]["keys"]}

    def claude_auth_file(self):
        """The file the installed gateway config reads the Claude token from (ADR 0034), or None."""
        cfg = yaml.safe_load((self.ap.gw_dir / "config.yaml").read_text())
        route, = [m for m in cfg["llm"]["models"] if m["name"] == "claude-*"]
        return route["auth"] and route["auth"]["key"]["value"]["file"]

    def hold_lock(self, lock, seconds):
        """Hold the lock file LOCK from another process for SECONDS; returns the Popen."""
        p = subprocess.Popen(["flock", "-o", str(lock), "/bin/sleep", str(seconds)],   # -o: only flock holds it
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)   # the sleep outlives a kill
        self.addCleanup(p.wait)
        self.addCleanup(p.kill)
        for _ in range(100):   # wait until it is really held
            if subprocess.run(["flock", "-n", str(lock), "true"]).returncode == 1:
                return p
            time.sleep(0.02)
        self.fail("couldn't take the lock")


class Invariants(TrellisCase):
    def tearDown(self):
        pass   # no trellis call is made here

    def test_equals_form_is_caught(self):
        for a in ("--privileged=true", "--cap-add=SYS_ADMIN", "--network=host", "--net=host", "--pid=host",
                  "--security-opt=seccomp=unconfined", "--device=/dev/kmsg", "--network=container:x"):
            with self.subTest(a), self.assertRaises(AssertionError):
                self.assert_nothing_forbidden(["create", "--read-only", a, "img"], a)

    def test_allowed_forms_pass(self):
        self.assert_nothing_forbidden(["run", "--network=none", "--cap-add=CHOWN",
                                       "--security-opt=no-new-privileges", "img"], "allowed")

    def test_secret_mounts_are_caught(self):
        s = self.ap.etc / "secrets"
        for a in (["-v", f"{s}/claude/operator.oauth_token:/t:ro"], [f"--volume={s}:/s"],
                  ["--mount", f"type=bind,source={s}/opencode_go_api_key,target=/k"], [f"--mount=type=bind,src={s},dst=/s"]):
            with self.subTest(a), self.assertRaises(AssertionError):
                self.assert_no_secret_mounts(["create", *a, "trellis/pi:1-abc"], a)
        self.assert_no_secret_mounts(["create", "-v", f"{s}/opencode_go_api_key:/k:ro", "trellis/gateway:1-abc"], "gw")


class Up(TrellisCase):
    def test_up_creates_hardened_infra(self):
        self.up()
        gw, dns = self.creates("tr-gateway"), self.creates("tr-dns")
        self.assertEqual((len(gw), len(dns)), (1, 1))
        self.assertEqual([c.args for c in self.ap.docker("rename")], [["rename", "tr-gateway-next", "tr-gateway"]])
        self.assertEqual(self.ap.containers().get("tr-gateway"), "true")
        self.assertNotIn("tr-gateway-next", self.ap.containers())
        g = gw[0]
        self.assertEqual(opt(g.argv, "--memory"), ["256m"])
        self.assertEqual(opt(g.argv, "--pids-limit"), ["256"])
        # secrets reach docker by name from the environment, never as values
        self.assertIn("SESSION_KEY", opt(g.argv, "-e"))
        self.assertIn("TELEGRAM_BOT_TOKEN", opt(g.argv, "-e"))
        self.assertEqual(g.env["TELEGRAM_BOT_TOKEN"], self.ap.secrets["telegram_bot_token"])
        self.assertEqual(g.env["SESSION_KEY"], (self.ap.gw_dir / "session_key").read_text())
        mounts = opt(g.argv, "-v")
        self.assertTrue(any(m.endswith(":/run/secrets/opencode_go_api_key:ro") for m in mounts), mounts)
        # ADR 0034: the Claude token, by path, read-only; the config sets it on the claude-* route
        claude = f"{self.ap.etc}/secrets/claude/operator.oauth_token:/run/secrets/claude_oauth_token:ro"
        self.assertEqual([m for m in mounts if "claude" in m], [claude])
        self.assertEqual(self.claude_auth_file(), "/run/secrets/claude_oauth_token")
        self.assertEqual(self.ap.units(), {"trellis-gateway.service", "trellis-resolver.service"})
        self.assertEqual(self.gateway_keys(), {})
        # the validation run used the rendered file
        self.assertTrue([c for c in self.ap.docker("run") if "--validate-only" in c.argv])

    def test_up_without_claude_token(self):
        # Optional (ADR 0034): the gateway starts, with no token mounted and none named in its config.
        (self.ap.etc / "secrets" / "claude" / "operator.oauth_token").unlink()
        self.up()
        gw, = self.creates("tr-gateway")
        self.assertFalse([m for m in opt(gw.argv, "-v") if "claude" in m])
        self.assertIsNone(self.claude_auth_file())
        validate, = [c for c in self.ap.docker("run") if "--validate-only" in c.argv]
        self.assertFalse([m for m in opt(validate.argv, "-v") if "claude" in m])

    def test_reload_into_a_gateway_without_the_token(self):
        # A token stored after the gateway started isn't in it: a config naming the file is refused with
        # the remedy, before anything changes; after up gateway, the reload goes through.
        tf = self.ap.etc / "secrets" / "claude" / "operator.oauth_token"
        tf.unlink()
        self.up()
        before = (self.ap.gw_dir / "config.yaml").read_text()
        self.ap.set_claude_token(self.ap.claude)
        self.ap.flag("gw-no-claude-token")
        m = self.ap.mark()
        p = self.ap.run("reload", check=False)
        self.assertIn("the running gateway has no Claude token", p.stderr)
        self.assertIn("trellis up gateway", p.stderr)
        self.assertEqual((self.ap.gw_dir / "config.yaml").read_text(), before)
        self.assertFalse([c for c in self.ap.docker("exec", m) if c.args[:3] == ["exec", "-i", "tr-gateway"]])
        self.ap.flag("gw-no-claude-token", False)   # what up gateway does: a container with the mount
        self.ap.run("up", "gateway", check=True)
        self.assertEqual(self.claude_auth_file(), "/run/secrets/claude_oauth_token")
        self.ap.run("reload", check=True)

    def test_up_refuses_missing_gateway_secrets(self):
        (self.ap.etc / "secrets" / "telegram_bot_token").write_text("")
        p = self.ap.run("up", "gateway", check=False)
        self.assertIn("missing in", p.stderr)
        self.assertEqual(self.creates("tr-gateway"), [])

    def test_up_refuses_invalid_gateway_config(self):
        self.ap.flag("fail-validate")
        p = self.ap.run("up", "gateway", check=False)
        self.assertIn("failed validation", p.stderr)
        self.assertEqual(self.creates("tr-gateway"), [])

    def test_up_gateway_failed_create_keeps_running_gateway(self):
        # Review F6: the new container is created before the old one is touched.
        self.up()
        self.ap.flag("fail-create-tr-gateway-next")
        m = self.ap.mark()
        p = self.ap.run("up", "gateway", check=False)
        self.assertIn("the running gateway is unchanged", p.stderr)
        self.assertEqual(self.ap.containers().get("tr-gateway"), "true")
        self.assertIn("trellis-gateway.service", self.ap.units())
        self.assertFalse([c for c in self.ap.calls(m) if c.prog == "sudo"])     # the unit wasn't touched
        self.assertFalse([c for c in self.ap.docker("rm", m) if "tr-gateway" in c.args])

    def test_up_gateway_failure_after_stop_restarts_a_gateway(self):
        # The swap fails at the start: the trap starts the container that exists (the new one) again.
        self.up()
        self.ap.flag("fail-enable-once-trellis-gateway.service")
        p = self.ap.run("up", "gateway", check=False)
        self.assertIn("up gateway failed while replacing", p.stderr)
        self.assertIn("started the gateway container that exists again", p.stderr)
        self.assertIn("trellis-gateway.service", self.ap.units())
        self.assertIn("tr-gateway", self.ap.containers())
        # the rename fails: the old container is gone and the new one can't take its name
        self.ap.flag("fail-rename")
        p = self.ap.run("up", "gateway", check=False)
        self.assertIn("the gateway is DOWN and its unit may be disabled", p.stderr)
        self.assertNotIn("trellis-gateway.service", self.ap.units())
        self.ap.flag("fail-rename", False)
        self.ap.run("up", "gateway", check=True)                       # a rerun recovers
        self.assertEqual(self.ap.containers().get("tr-gateway"), "true")
        self.assertNotIn("tr-gateway-next", self.ap.containers())
        self.assertIn("trellis-gateway.service", self.ap.units())

    def test_down(self):
        self.up()
        self.ap.run("down", check=True)
        self.assertEqual(self.ap.units(), set())
        self.assertEqual(self.ap.containers(), {})


class Spawn(TrellisCase):
    def setUp(self):
        super().setUp()
        self.up()

    def check_agent(self, profile, name, kind):
        prefix = "pi-" if kind == "pi" else "zc-"
        cs = self.creates(prefix + name)
        self.assertEqual(len(cs), 1)
        c = cs[0]
        mem, pids = PROFILE_LIMITS[profile]
        self.assertEqual(opt(c.argv, "--user"), [AGENT_UID])
        self.assertEqual(opt(c.argv, "--memory"), [mem])
        self.assertEqual(opt(c.argv, "--memory-swap"), [mem])
        self.assertEqual(opt(c.argv, "--pids-limit"), [pids])
        self.assertIn("trellis.role=agent", opt(c.argv, "--label"))
        self.assertIn(f"trellis.profile={profile}", opt(c.argv, "--label"))
        net = yaml.safe_load((REPO / "profiles" / f"{profile}.yaml").read_text())["network"]
        self.assertEqual(opt(c.argv, "--network"), [f"tr-{net}"])
        unit = f"trellis-{'pi' if kind == 'pi' else 'agent'}@{name}.service"
        self.assertIn(unit, self.ap.units())
        d = self.ap.agents / name
        tok = (d / "token").read_text().strip()
        self.assertRegex(tok, r"^[0-9a-f]{64}$")
        self.assertFalse((d / "token.new").exists())
        self.assertEqual(self.gateway_keys()[name]["key"], tok)
        cfg = d / ("models.json" if kind == "pi" else "config.toml")
        self.assertIn(tok, cfg.read_text())
        if kind == "pi":
            # ADR 0032: pi's MCP config, rendered and mounted read-only like models.json, always
            self.assertIn(f"{d}/mcp.json:{STATE}/mcp.json:ro", opt(c.argv, "-v"))
            servers = json.loads((d / "mcp.json").read_text())["mcpServers"]
            self.assertEqual(servers.get("trellis", {}).get("headers"),
                             {"Authorization": f"Bearer {tok}"} if servers else None)
        self.assertEqual((d / "profile").read_text().strip(), profile)
        self.assertEqual((d / "kind").read_text().strip(), kind)
        resolv = (d / "resolv.conf").read_text()
        self.assertIn("172.30.10.3" if net == "web" else "127.0.0.1", resolv)
        return c

    def test_spawn_pi_sealed(self):
        self.spawn("pi-sealed", "quiet")
        self.check_agent("pi-sealed", "quiet", "pi")

    def test_spawn_pi_claude(self):
        self.spawn("pi-claude", "claudy")
        c = self.check_agent("pi-claude", "claudy", "pi")
        self.assertIn("ANTHROPIC_CUSTOM_HEADERS", opt(c.argv, "-e"))
        self.assertIn("TRELLIS_CLAUDE_MODEL=claude-opus-5-5", opt(c.argv, "-e"))
        self.assertIn("ANTHROPIC_BASE_URL=http://gateway:4000", opt(c.argv, "-e"))
        self.assertIn("TRELLIS_SKILLS=grilling grill-me deslop", opt(c.argv, "-e"))   # ADR 0033
        # ADR 0034: no Claude token from trellis (the image's placeholder stands); the gateway adds it
        self.assertFalse([e for e in opt(c.argv, "-e") if e.startswith("CLAUDE_CODE_OAUTH_TOKEN")])
        tok = (self.ap.agents / "claudy" / "token").read_text().strip()
        self.assertEqual(c.env, {"ANTHROPIC_CUSTOM_HEADERS": f"x-trellis-token: {tok}"})
        self.assertEqual(self.gateway_keys()["claudy"]["allowedModels"], ["deepseek-v4.1-flash", "claude-*"])

    def test_spawn_pi_lead_gets_the_broker(self):
        self.spawn("pi-lead", "lead")
        self.check_agent("pi-lead", "lead", "pi")
        servers = json.loads((self.ap.agents / "lead" / "mcp.json").read_text())["mcpServers"]
        self.assertEqual(list(servers), ["trellis"])
        self.assertEqual(servers["trellis"]["url"], "http://gateway:3000/mcp")

    def test_spawn_zeroclaw(self):
        self.spawn("web", "assistant")
        c = self.check_agent("web", "assistant", "zeroclaw")
        self.assertEqual(c.env, {})
        self.assertIn("[agents.assistant]", (self.ap.agents / "assistant" / "config.toml").read_text())

    def test_spawn_pi_web(self):
        self.spawn("pi-web")                                # the name defaults to the profile's
        c = self.check_agent("pi-web", "pi-web", "pi")
        self.assertEqual(json.loads((self.ap.agents / "pi-web" / "mcp.json").read_text()), {"mcpServers": {}})
        self.assertNotIn("CLAUDE_CODE_OAUTH_TOKEN", opt(c.argv, "-e"))
        self.assertEqual(c.env, {})
        self.assertIn("TRELLIS_SKILLS=", opt(c.argv, "-e"))                    # no skills in pi-web

    def test_spawn_refusals(self):
        self.spawn("pi-web", "one")
        (self.ap.opt / "profiles" / "bad.yaml").write_text("kind: pi\nnetwork: host\n")
        cases = [
            (("spawn", "pi-web", "one"), "already exists"),
            (("spawn", "bad", "zc"), "network must be"),       # a profile that doesn't validate
            (("spawn", "nosuch"), "no such profile"),
            (("spawn", "../profiles/web"), "invalid name"),
            (("spawn",), "usage"),
            (("spawn", "web", "a", "b"), "usage"),
        ]
        for args, msg in cases:
            with self.subTest(args=args):
                m = self.ap.mark()
                p = self.ap.run(*args, check=False)
                self.assertIn(msg, p.stderr)
                self.assertEqual(self.ap.docker("create", m), [])

    def test_spawn_claude_token_problems(self):
        tf = self.ap.etc / "secrets" / "claude" / "operator.oauth_token"
        for content, msg in (("sk-ant-api03-" + "x" * 40, "doesn't look like"), ("", "doesn't look like"),
                             ("sk-ant-oat01-short", "doesn't look like"), (None, "no Claude token")):
            with self.subTest(content=content):
                if content is None:
                    tf.unlink()
                else:
                    tf.write_text(content)
                m = self.ap.mark()
                p = self.ap.run("spawn", "pi-claude", "c", check=False)
                self.assertIn(msg, p.stderr)
                self.assertEqual(self.ap.docker("create", m), [])
                self.assertFalse((self.ap.agents / "c").exists())

    def test_spawn_needs_gateway_and_resolver(self):
        self.ap.set_container("tr-gateway", running=False)
        p = self.ap.run("spawn", "pi-sealed", "a", check=False)
        self.assertIn("gateway isn't running", p.stderr)
        self.ap.set_container("tr-gateway", running=True)
        self.ap.set_container("tr-dns", running=False)
        p = self.ap.run("spawn", "pi-web", "b", check=False)
        self.assertIn("resolver isn't running", p.stderr)
        self.assertEqual(self.creates("pi-a") + self.creates("pi-b"), [])

    def test_failed_check_leaves_no_gateway_key(self):
        # pi doesn't list the profile's model: the config check fails before the token is registered.
        self.ap.flag("bad-models")
        m = self.ap.mark()
        p = self.ap.run("spawn", "pi-web", "x", check=False)
        self.assertIn("doesn't know deepseek-v4.1-flash", p.stderr)
        self.assertIn("failed part-way; clean up with: trellis destroy x", p.stderr)
        self.assertNotIn("x", self.gateway_keys())
        self.assertEqual(self.ap.docker("create", m), [])
        self.assertFalse((self.ap.agents / "x" / "token").exists())
        self.assertNotIn("gateway key may be registered", p.stderr)   # the token was never in place
        self.ap.flag("bad-models", False)
        self.ap.run("destroy", "x", check=True)
        self.assertFalse((self.ap.agents / "x").exists())

    def test_failed_apply_says_the_key_may_be_registered(self):
        # Review F15: the token is in place when the gateway apply fails; destroy revokes it.
        self.ap.flag("no-reload")
        p = self.ap.run("spawn", "pi-web", "y", check=False)
        self.assertIn("didn't reload its config", p.stderr)
        self.assertIn("clean up with: trellis destroy y. Its gateway key may be registered; destroy revokes it.",
                      p.stderr)
        self.assertTrue((self.ap.agents / "y" / "token").exists())
        self.ap.flag("no-reload", False)
        self.assertIn("gateway key for y revoked", self.ap.run("destroy", "y", check=True).stdout)
        self.assertNotIn("y", self.gateway_keys())


class Recreate(TrellisCase):
    def setUp(self):
        super().setUp()
        self.up()

    def test_recreate_keeps_token(self):
        self.ap.run("spawn", "pi-claude", "cc", check=True)
        tok = (self.ap.agents / "cc" / "token").read_text()
        m = self.ap.mark()
        p = self.ap.run("recreate", "cc", check=True)
        self.assertIn("recreated", p.stdout)
        self.assertEqual((self.ap.agents / "cc" / "token").read_text(), tok)
        cs = self.creates("pi-cc", m)
        self.assertEqual(len(cs), 1)
        self.assertEqual(cs[0].env, {"ANTHROPIC_CUSTOM_HEADERS": f"x-trellis-token: {tok.strip()}"})
        self.assertEqual(opt(cs[0].argv, "--memory"), ["2g"])
        # the gateway config didn't change, so it wasn't re-applied
        self.assertFalse([c for c in self.ap.docker("exec", m) if "tr-gateway" in c.argv])
        self.assertEqual(sorted(p.name for p in (self.ap.agents / "cc").glob("*.new")), [])

    def test_new_claude_token_needs_only_up_gateway(self):
        # ADR 0034: rotation is bin/claude-token, then up gateway; no agent is touched.
        self.ap.run("spawn", "pi-claude", "cc", check=True)
        self.ap.claude = "sk-ant-oat01-" + "N" * 50
        self.ap.set_claude_token(self.ap.claude)
        m = self.ap.mark()
        self.ap.run("up", "gateway", check=True)
        gw, = self.creates("tr-gateway", m)
        self.assertIn(f"{self.ap.etc}/secrets/claude/operator.oauth_token:/run/secrets/claude_oauth_token:ro",
                      opt(gw.argv, "-v"))
        self.assertEqual(self.creates("pi-cc", m), [])
        self.assertFalse([c for c in self.ap.calls(m) if c.prog == "sudo" and "trellis-pi@cc.service" in c.argv])

    def test_recreate_renders_mcp_json_from_the_profile(self):
        # A grant added to the profile gives the agent the broker's tools at the next recreate; the check
        # container sees the new files before they replace the old ones.
        self.ap.run("spawn", "pi-web", "pw", check=True)
        d = self.ap.agents / "pw"
        self.assertEqual(json.loads((d / "mcp.json").read_text()), {"mcpServers": {}})
        prof = self.ap.opt / "profiles" / "pi-web.yaml"
        prof.write_text(prof.read_text() + "grants: {notify: true}\n")
        m = self.ap.mark()
        self.ap.run("recreate", "pw", check=True)
        checks = [c for c in self.ap.docker("run", m) if "trellis-pi" in c.argv]
        self.assertTrue(checks)
        for c in checks:
            self.assertIn(f"{d}/mcp.json.new:{STATE}/mcp.json:ro", opt(c.argv, "-v"))
        c, = self.creates("pi-pw", m)
        self.assertIn(f"{d}/mcp.json:{STATE}/mcp.json:ro", opt(c.argv, "-v"))
        tok = (d / "token").read_text().strip()
        self.assertEqual(json.loads((d / "mcp.json").read_text())["mcpServers"]["trellis"]["headers"],
                         {"Authorization": f"Bearer {tok}"})
        self.assertEqual(list(d.glob("*.new")), [])

    def test_recreate_reapplies_changed_budget(self):
        self.ap.run("spawn", "pi-web", "pw", check=True)
        prof = self.ap.opt / "profiles" / "pi-web.yaml"
        prof.write_text(prof.read_text().replace("usd_per_day: 5 ", "usd_per_day: 7 "))
        m = self.ap.mark()
        p = self.ap.run("recreate", "pw", check=True)
        self.assertIn("gateway config re-applied", p.stdout)
        self.assertTrue([c for c in self.ap.docker("exec", m) if "tr-gateway" in c.argv])
        self.assertEqual(self.gateway_keys()["pw"]["budgets"][0]["limit"]["amount"], 7)

    def test_bad_profile_leaves_agent_running(self):
        self.ap.run("spawn", "web", "zz", check=True)
        before = (self.ap.agents / "zz" / "config.toml").read_text()
        prof = self.ap.opt / "profiles" / "web.yaml"
        prof.write_text(prof.read_text().replace("model: deepseek-v4.1-flash", "model: unpriced-model"))
        m = self.ap.mark()
        p = self.ap.run("recreate", "zz", check=False)
        self.assertIn("no price", p.stderr)
        later = self.ap.calls(m)
        self.assertFalse([c for c in later if c.prog == "sudo"], later)
        self.assertFalse([c for c in later if c.args[:1] in (["rm"], ["create"])], later)
        self.assertEqual((self.ap.agents / "zz" / "config.toml").read_text(), before)
        self.assertEqual(list((self.ap.agents / "zz").glob("*.new")), [])
        self.assertIn("trellis-agent@zz.service", self.ap.units())

    def test_recreate_refusals(self):
        self.ap.run("spawn", "web", "zz", check=True)
        (self.ap.agents / "zz" / "profile").write_text("pi-web\n")   # the kind changed
        p = self.ap.run("recreate", "zz", check=False)
        self.assertIn("destroy and spawn", p.stderr)
        for args, msg in ((("recreate", "nobody"), "no such agent"), (("recreate",), "usage"),
                          (("recreate", "a", "b"), "usage")):
            with self.subTest(args=args):
                self.assertIn(msg, self.ap.run(*args, check=False).stderr)
        self.assertEqual(len(self.creates("zc-zz")), 1)

    def test_changed_kind_refused_without_a_container(self):
        # A recreate that failed after removing the container leaves none to tell the kind by: the kind
        # recorded at spawn still refuses a profile whose kind changed.
        self.ap.run("spawn", "web", "zz", check=True)
        (self.ap.state / "containers" / "zc-zz").unlink()
        (self.ap.agents / "zz" / "profile").write_text("pi-web\n")
        m = self.ap.mark()
        p = self.ap.run("recreate", "zz", check=False)
        self.assertIn("now kind pi, but zz was a zeroclaw agent", p.stderr)
        self.assertEqual(self.ap.docker("create", m), [])

    def test_records_the_kind_of_an_agent_spawned_before_kinds_were(self):
        self.ap.run("spawn", "pi-web", "old", check=True)
        (self.ap.agents / "old" / "kind").unlink()
        self.ap.run("recreate", "old", check=True)
        self.assertEqual((self.ap.agents / "old" / "kind").read_text(), "pi\n")


class Destroy(TrellisCase):
    def setUp(self):
        super().setUp()
        self.up()

    def test_destroy(self):
        for profile, name, cname, unit in (("pi-claude", "a1", "pi-a1", "trellis-pi@a1.service"),
                                           ("web", "a2", "zc-a2", "trellis-agent@a2.service")):
            with self.subTest(profile=profile):
                self.ap.run("spawn", profile, name, check=True)
                p = self.ap.run("destroy", name, check=True)
                self.assertIn("revoked", p.stdout)
                self.assertNotIn(name, self.gateway_keys())
                self.assertNotIn(cname, self.ap.containers())
                self.assertNotIn(unit, self.ap.units())
                self.assertFalse((self.ap.agents / name).exists())

    def test_destroy_keep_workspace(self):
        self.ap.run("spawn", "pi-web", "kw", check=True)
        (self.ap.agents / "kw" / "workspace" / "file").write_text("keep me")
        self.ap.run("destroy", "kw", "--keep-workspace", check=True)
        d = self.ap.agents / "kw"
        self.assertEqual(sorted(p.name for p in d.iterdir()), ["workspace"])
        self.assertEqual((d / "workspace" / "file").read_text(), "keep me")
        self.assertNotIn("kw", self.gateway_keys())
        # spawning again reuses it, with a new token
        p = self.ap.run("spawn", "pi-web", "kw", check=True)
        self.assertIn("reusing the kept workspace", p.stdout)

    def test_destroy_keeps_token_until_revocation_is_confirmed(self):
        # Review F7: if the gateway config can't be applied, the token is kept (so a rerun revokes the
        # key) and destroy says the key may still be live; nothing else is removed.
        self.ap.run("spawn", "pi-web", "dk", check=True)
        d = self.ap.agents / "dk"
        tok = (d / "token").read_text()
        for flag, why in (("fail-validate", "validation"), ("no-reload", "reload")):
            with self.subTest(failure=why):
                self.ap.flag(flag)
                p = self.ap.run("destroy", "dk", check=False)
                self.ap.flag(flag, False)
                self.assertIn("before its gateway key was confirmed revoked", p.stderr)
                self.assertNotIn("revoked\n", p.stdout)
                self.assertEqual((d / "token").read_text(), tok)
                self.assertFalse((d / "token.revoking").exists())
                self.assertTrue((d / "profile").exists() and (d / "workspace").is_dir())
                if flag == "fail-validate":       # nothing was installed: the gateway still has the key
                    self.assertIn("dk", self.gateway_keys())
        p = self.ap.run("destroy", "dk", check=True)
        self.assertIn("gateway key for dk revoked", p.stdout)
        self.assertNotIn("dk", self.gateway_keys())
        self.assertFalse(d.exists())

    def test_destroy_restores_a_token_set_aside(self):
        # A destroy killed mid-revocation leaves token.revoking: the next destroy puts it back and revokes.
        self.ap.run("spawn", "pi-web", "dr", check=True)
        d = self.ap.agents / "dr"
        (d / "token").rename(d / "token.revoking")
        p = self.ap.run("destroy", "dr", check=True)
        self.assertIn("gateway key for dr revoked", p.stdout)
        self.assertFalse(d.exists())

    def test_destroy_stops_the_kind_it_spawned(self):
        # The agent's profile now names a profile of the other kind: destroy still stops what spawn started.
        self.ap.run("spawn", "web", "zz", check=True)
        (self.ap.agents / "zz" / "profile").write_text("pi-web\n")
        self.ap.run("destroy", "zz", check=True)
        self.assertNotIn("zc-zz", self.ap.containers())
        self.assertNotIn("trellis-agent@zz.service", self.ap.units())
        self.assertFalse((self.ap.agents / "zz").exists())

    def test_destroy_an_agent_spawned_before_kinds_were_recorded(self):
        for profile, name, cname, unit in (("pi-web", "op", "pi-op", "trellis-pi@op.service"),
                                           ("web", "oz", "zc-oz", "trellis-agent@oz.service")):
            with self.subTest(profile=profile):
                self.ap.run("spawn", profile, name, check=True)
                (self.ap.agents / name / "kind").unlink()
                self.ap.run("destroy", name, check=True)
                self.assertNotIn(cname, self.ap.containers())
                self.assertNotIn(unit, self.ap.units())

    def test_destroy_refusals(self):
        for args, msg in ((("destroy", "ghost"), "no such agent"), (("destroy", "x", "--force"), "unknown option"),
                          (("destroy",), "usage")):
            with self.subTest(args=args):
                self.assertIn(msg, self.ap.run(*args, check=False).stderr)


class GatewayLock(TrellisCase):
    """Review F8: every command that renders or applies the gateway config holds $TR_HOME/gateway.lock;
    kill-all never waits for it."""

    def setUp(self):
        super().setUp()
        self.up()
        self.lock = self.ap.home / "gateway.lock"

    def test_commands_wait_for_the_lock(self):
        self.ap.run("spawn", "pi-web", "lk", check=True)
        for args in (("reload",), ("spawn", "pi-web", "lk2"), ("recreate", "lk"), ("destroy", "lk2"),
                     ("up", "gateway")):
            with self.subTest(args=args):
                holder = self.hold_lock(self.lock, 60)
                p = subprocess.Popen([str(self.ap.opt / "bin" / "trellis"), *args], env=self.ap.env(),
                                     stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                     text=True)
                first = p.stdout.readline()     # trellis blocks on the lock right after saying so
                self.assertIn("waiting for another trellis command to finish with the gateway config", first)
                time.sleep(0.3)
                self.assertIsNone(p.poll())     # still waiting while the lock is held
                holder.kill()
                out, err = p.communicate(timeout=60)
                self.ap._collect_tokens()
                self.assertEqual(p.returncode, 0, out + err)

    def test_kill_all_and_resume_with_the_lock(self):
        holder = self.hold_lock(self.lock, 120)
        p = self.ap.run("kill-all", check=True)                      # never waits
        self.assertIsNone(holder.poll())    # back while the lock is still held: no timing to get wrong
        self.assertNotIn("waiting", p.stdout)
        self.assertEqual((self.ap.gw_dir / "config.yaml").read_text(), (REPO / "gateway" / "deny-all.yaml").read_text())

    def test_kill_switch_set_during_an_apply_wins(self):
        # kill-all doesn't take the lock, so it can set the switch after a command rendered the normal
        # config; that command puts deny-all back after installing.
        self.ap.run("spawn", "pi-web", "kw", check=True)
        for running in (True, False):
            with self.subTest(gateway_running=running):
                (self.ap.home / "killed").unlink(missing_ok=True)
                self.ap.set_container("tr-gateway", running=running)
                (self.ap.gw_dir / "config.yaml").write_text("old\n")
                self.ap.flag("validate-sets-kill")
                p = self.ap.run("reload", check=False)
                self.ap.flag("validate-sets-kill", False)
                self.assertIn("kill-all ran meanwhile", p.stderr)
                self.assertEqual((self.ap.gw_dir / "config.yaml").read_text(),
                                 (REPO / "gateway" / "deny-all.yaml").read_text())


class AgentLock(TrellisCase):
    """spawn, recreate and destroy hold the agent's own lock ($AGENTS_DIR/.<name>.lock), and refuse at once
    while another trellis holds it; other agents and kill-all don't wait for it."""

    def setUp(self):
        super().setUp()
        self.up()

    def lock(self, name):
        return self.ap.agents / f".{name}.lock"

    def test_busy_agent_is_refused_untouched(self):
        self.spawn("pi-web", "lk")
        tok = (self.ap.agents / "lk" / "token").read_text()
        for args in (("spawn", "pi-web", "lk"), ("recreate", "lk"), ("destroy", "lk"), ("spawn", "pi-web", "new")):
            with self.subTest(args=args):
                holder = self.hold_lock(self.lock(args[-1]), 60)
                m = self.ap.mark()
                p = self.ap.run(*args, check=False)
                holder.kill()
                self.assertIn(f"another trellis command (spawn, recreate or destroy) is working on agent {args[-1]}",
                              p.stderr)
                later = self.ap.calls(m)
                self.assertFalse([c for c in later if c.prog == "sudo" or c.args[:1] in (["create"], ["rm"], ["exec"])],
                                 later)
        self.assertEqual((self.ap.agents / "lk" / "token").read_text(), tok)
        self.assertIn("trellis-pi@lk.service", self.ap.units())
        self.assertFalse((self.ap.agents / "new").exists())

    def test_other_agents_and_kill_all_go_ahead(self):
        self.spawn("pi-web", "lk")
        holder = self.hold_lock(self.lock("lk"), 120)
        self.spawn("pi-web", "other")
        self.ap.run("destroy", "other", check=True)
        self.ap.run("kill-all", check=True)                          # never waits (ADR 0023)
        self.assertIsNone(holder.poll())    # back while the lock is still held
        self.assertEqual(self.ap.containers().get("pi-lk"), "false")
        self.assertNotIn("trellis-pi@lk.service", self.ap.units())


class ExitHandlers(TrellisCase):
    """bin/trellis's one EXIT trap runs every command's failure handler and removes its temporary files."""

    def test_one_exit_trap(self):
        # A command's own `trap ... EXIT` would replace on_exit, and every other handler with it.
        traps = [(f.name, line.strip()) for f in [REPO / "bin" / "trellis", *sorted((REPO / "lib" / "trellis").glob("*.sh"))]
                 for line in f.read_text().splitlines() if re.match(r"\s*trap\b", line)]
        self.assertEqual(traps, [("trellis", "trap on_exit EXIT"),
                                 ("bundle.sh", "trap cleanup EXIT")],   # inside the container's fixed script
                         "add the handler to on_exit in bin/trellis instead")

    def test_recreate_failure_after_the_stop(self):
        self.up()
        self.spawn("pi-web", "rc")
        self.ap.flag("fail-create-pi-rc")
        p = self.ap.run("recreate", "rc", check=False)
        self.assertIn("recreate of rc failed after stopping it", p.stderr)
        self.assertEqual(list((self.ap.agents / "rc").glob("*.new")), [])

    def test_resume_failure_after_up_gateway_failure(self):
        self.up()
        self.ap.run("kill-all", check=True)
        self.ap.flag("fail-enable-once-trellis-gateway.service")
        p = self.ap.run("resume", check=False)
        up = p.stderr.find("started the gateway container that exists again")
        resume = p.stderr.find("the kill switch is lifted, but the gateway didn't start")
        self.assertTrue(0 <= up < resume, p.stderr)

    def test_no_temporary_files_left(self):
        self.up()
        self.spawn("pi-web", "tf")
        tmp = Path(tempfile.mkdtemp(prefix="tr-trellis-tmpdir-"))
        self.addCleanup(shutil.rmtree, tmp, True)
        for args, stdin in ((("ps",), None), (("notify",), b"hello"), (("kill-all",), None)):
            with self.subTest(args=args):
                p = subprocess.run([str(self.ap.opt / "bin" / "trellis"), *args], input=stdin or b"",
                                   env=self.ap.env(TMPDIR=str(tmp)), capture_output=True, timeout=60)
                self.assertEqual(p.returncode, 0, p.stderr)
                self.assertEqual(list(tmp.iterdir()), [])


class ImageTags(TrellisCase):
    def test_base_image_digest_is_in_the_tags(self):
        # Review F5: a new BASE_IMAGE builds new gateway, resolver and ZeroClaw images.
        def tags():
            return {a for c in self.ap.docker("image") for a in c.args if a.startswith("trellis/")}
        self.up()
        self.ap.run("spawn", "web", "zt", check=True)
        before = tags()
        self.assertEqual(len(before), 3)
        v = self.ap.opt / "versions.env"
        text = v.read_text()
        self.assertRegex(text, r"(?m)^BASE_IMAGE=debian:bookworm-slim@sha256:[0-9a-f]{64}$")
        v.write_text(re.sub(r"(?m)^BASE_IMAGE=.*$", "BASE_IMAGE=debian:bookworm-slim@sha256:" + "0" * 64, text))
        m = self.ap.mark()
        self.up()
        self.ap.run("recreate", "zt", check=True)
        after = {a for c in self.ap.docker("image", m) for a in c.args if a.startswith("trellis/")}
        self.assertEqual(len(after), 3)
        self.assertFalse(before & after, (before, after))

    def test_lazy_tags_match_the_old_eager_scheme_for_each_image(self):
        # The tags trellis computes lazily at use are byte-for-byte the old eager calculation (ADR 0014,
        # 0021): sha256 of each file's sha256sum line in LC_ALL=C order plus each build arg line, first 12 hex.
        versions = dict(line.split("=", 1) for line in (self.ap.opt / "versions.env").read_text().splitlines()
                        if "=" in line and not line.startswith("#"))
        images = [
            ("gateway", "AGENTGATEWAY_VERSION",
             ["BASE_IMAGE", "AGENTGATEWAY_VERSION", "AGENTGATEWAY_ASSET", "AGENTGATEWAY_SHA256"]),
            ("resolver", "BLOCKY_VERSION",
             ["BASE_IMAGE", "BLOCKY_VERSION", "BLOCKY_ASSET", "BLOCKY_SHA256"]),
            ("zeroclaw", "ZEROCLAW_VERSION",
             ["BASE_IMAGE", "ZEROCLAW_VERSION", "ZEROCLAW_ASSET", "ZEROCLAW_SHA256"]),
            ("pi", "PI_VERSION",
             ["NODE_IMAGE", "PI_VERSION", "CLAUDE_CODE_VERSION", "CLAUDE_CODE_SHA256",
              "AGENTGATEWAY_VERSION", "AGENTGATEWAY_ASSET", "AGENTGATEWAY_SHA256",
              "GH_VERSION", "GH_ASSET", "GH_SHA256"]),
        ]
        root = self.ap.opt / "images"
        expected = set()
        for name, version_key, arg_keys in images:
            image_dir = root / name
            files = sorted((p for p in image_dir.rglob("*") if p.is_file() and not p.is_symlink()),
                           key=lambda p: os.fsencode("./" + p.relative_to(image_dir).as_posix()))
            digest = hashlib.sha256()
            for p in files:
                rel = "./" + p.relative_to(image_dir).as_posix()
                digest.update(f"{hashlib.sha256(p.read_bytes()).hexdigest()}  {rel}\n".encode())
            for key in arg_keys:
                digest.update(f"{key}={versions[key]}\n".encode())
            expected.add(f"trellis/{name}:{versions[version_key]}-{digest.hexdigest()[:12]}")
        self.up()
        self.ap.run("spawn", "pi-web", "ztp", check=True)
        self.ap.run("spawn", "web", "ztz", check=True)
        used = {a for c in self.ap.docker("image") for a in c.args if a.startswith("trellis/")}
        self.assertEqual(used, expected)


class Names(TrellisCase):
    # Every command validates names with the same check; a few kinds of bad name per command is enough
    # (render.py's tests and NAME_RE cover the pattern). An empty name means "the default" (spawn: the
    # profile's name; up/down: both), so it isn't here.
    BAD = ["Bad", "-x", "../x", "a" * 32, "x;id", "a\nb"]

    # one test per command (generated below the class), so they run in parallel
    NAME_CMDS = {"spawn_name": ("spawn", "pi-web", "{}"), "spawn_profile": ("spawn", "{}"), "destroy": ("destroy", "{}"),
                 "recreate": ("recreate", "{}"), "logs": ("logs", "{}"), "diag": ("diag", "{}"),
                 "attach": ("attach", "{}"), "run": ("run", "{}"), "push": ("push", "{}"), "pull": ("pull", "{}"),
                 "up": ("up", "{}"), "down": ("down", "{}"),
                 "bundle_in_agent": ("bundle-in", "{}", "repo"), "bundle_in_repo": ("bundle-in", "ws", "{}"),
                 "bundle_out_agent": ("bundle-out", "{}", "repo"), "bundle_out_repo": ("bundle-out", "ws", "{}"),
                 "as": ("--as", "{}", "status", "--json")}

    def check_invalid_names(self, cmd):
        for name in self.BAD:
            args = [a.replace("{}", name) for a in cmd]
            with self.subTest(args=args):
                m = self.ap.mark()
                p = self.ap.run(*args, check=False)
                self.assertNotEqual(p.returncode, 0)
                self.assertRegex(p.stderr, r"invalid name|usage|no such profile")
                self.assertEqual(self.ap.calls(m), [], "a refused name still reached a stub")

    def test_reserved_names(self):
        for args in (("spawn", "pi-web", "gateway"), ("spawn", "web", "resolver"), ("destroy", "gateway"),
                     ("spawn", "pi-web", "operator"), ("--as", "operator", "status", "--json"),
                     ("recreate", "resolver"), ("diag", "gateway"), ("attach", "gateway"), ("run", "resolver"),
                     ("push", "gateway"), ("pull", "resolver"), ("bundle-in", "gateway", "repo"),
                     ("bundle-out", "resolver", "repo")):
            with self.subTest(args=args):
                m = self.ap.mark()
                p = self.ap.run(*args, check=False)
                self.assertIn("reserved name", p.stderr)
                self.assertEqual(self.ap.calls(m), [])

    def test_unknown_subcommands(self):
        for args in (("frobnicate",), ("--docker", "ps"), ("SPAWN", "web"), ("spawn-all",), ("exec", "x", "sh"),
                     ("stats",), ("backup", "f"), ("restore", "f")):
            with self.subTest(args=args):
                p = self.ap.run(*args, check=False)
                self.assertEqual(p.returncode, 2)
                self.assertIn("usage: trellis", p.stderr)
        for args in (("ps", "x"), ("reload", "x"), ("diag",), ("logs",), ("push",), ("run", "a", "--bogus"),
                     ("kill-all", "now"), ("resume", "x"), ("bundle-in", "a"), ("bundle-out", "a", "b", "c"),
                     ("up", "zz"), ("down", "zz")):
            with self.subTest(args=args):
                self.ap.run(*args, check=False)
        self.assertEqual(self.ap.calls(), [])
        self.assertEqual(self.ap.run("--help", check=True).stdout.split()[0], "usage:")

    def test_readme_and_usage_list_every_command(self):
        # bin/trellis's dispatch is what exists; README's layout table and the usage text must say the same.
        text = (REPO / "bin" / "trellis").read_text()
        dispatch = sorted(c for alts in re.findall(r'(?m)^ +([a-z|-]+)\) +cmd_\w+ "\$@" ;;$', text)
                          for c in alts.split("|"))
        self.assertIn("kill-all", dispatch)
        row = [line for line in (REPO / "README.md").read_text().splitlines() if line.startswith("| `bin/trellis` |")]
        self.assertEqual(len(row), 1, "README.md: no single `bin/trellis` row in the layout table")
        self.assertEqual(sorted(re.findall(r"`([a-z-]+)`", row[0].split("stack:", 1)[1])), dispatch, "README.md")
        usage = self.ap.run("--help", check=True).stdout
        self.assertEqual(sorted(re.findall(r"(?m)^  ([a-z][a-z-]*)", usage)), dispatch, "trellis --help")

    def test_only_trellis(self):
        p = self.ap.run("status", user="operator", check=False)
        self.assertIn("run as trellis", p.stderr)
        self.assertEqual(self.ap.calls(), [])



for _key, _cmd in Names.NAME_CMDS.items():
    setattr(Names, f"test_invalid_names_{_key}", lambda self, c=_cmd: self.check_invalid_names(c))

class Workspace(TrellisCase):
    def setUp(self):
        super().setUp()
        self.up()
        self.ap.run("spawn", "pi-web", "ws", check=True)
        self.ctl = str(self.ap.opt / "bin" / "trellis")

    def test_push_pull_run_refuse_a_terminal(self):
        for args, stdin_tty, stdout_tty, msg in ((["push", "ws"], True, False, "give the archive on stdin"),
                                                 (["pull", "ws"], False, True, "redirect the archive"),
                                                 (["run", "ws"], True, False, "give the task on stdin"),
                                                 (["bundle-in", "ws", "repo"], True, False, "give the bundle on stdin"),
                                                 (["bundle-out", "ws", "repo"], False, True, "redirect the bundle")):
            with self.subTest(args=args):
                m = self.ap.mark()
                rc, out, err = run_pty([self.ctl, *args], self.ap.env(), stdin_tty=stdin_tty, stdout_tty=stdout_tty)
                self.assertNotEqual(rc, 0)
                self.assertIn(msg, err)
                self.assertFalse(self.ap.docker("exec", m))

    def test_bundle_fixed_args(self):
        # The bundle travels on stdin/stdout only; the fixed script and the validated names are the only
        # arguments (ADR 0020).
        secret_bundle = b"BUNDLE-CONTENT-" + bytes(range(65, 91))
        m = self.ap.mark()
        self.ap.run("bundle-in", "ws", "repo", stdin=secret_bundle, check=True)
        p = self.ap.run("bundle-out", "ws", "repo", check=True)
        self.assertIn("untrusted agent output", p.stderr)
        ins, outs = self.ap.docker("exec", m)
        script_in, script_out = (self.bundle_script(v) for v in ("BUNDLE_IN_SH", "BUNDLE_OUT_SH"))
        self.assertEqual(ins.args, ["exec", "-i", "pi-ws", "sh", "-c", script_in, "sh", "repo", "ws"])
        self.assertEqual(outs.args, ["exec", "pi-ws", "sh", "-c", script_out, "sh", "repo"])
        for c in self.ap.calls(m):
            self.assertNotIn("BUNDLE-CONTENT", "\0".join(c.argv))
        self.ap.set_container("pi-ws", running=False)
        self.assertIn("isn't running", self.ap.run("bundle-in", "ws", "repo", stdin=b"x", check=False).stderr)

    @staticmethod
    def bundle_script(var):
        return subprocess.run(["bash", "-c", f'source "$1"; printf %s "${var}"', "bash",
                               str(REPO / "lib" / "trellis" / "bundle.sh")],
                              capture_output=True, text=True, check=True).stdout

    def test_push_pull_fixed_args(self):
        m = self.ap.mark()
        self.ap.run("push", "ws", stdin=b"not really a tgz", check=True)
        self.ap.run("pull", "ws", check=True)
        ex = [c.args for c in self.ap.docker("exec", m)]
        self.assertEqual(ex, [["exec", "-i", "pi-ws", "tar", "-xzf", "-", "--no-same-owner",
                               "--no-same-permissions", "-C", "/workspace"],
                              ["exec", "pi-ws", "tar", "-czf", "-", "-C", "/workspace", "."]])

    def test_run_and_attach(self):
        m = self.ap.mark()
        self.ap.run("run", "ws", "--json", stdin=b"do a thing", check=True)
        self.assertEqual(self.ap.docker("exec", m)[-1].args,
                         ["exec", "-i", "pi-ws", "trellis-pi", "--mode", "json"])
        self.ap.run("spawn", "web", "zc", check=True)
        self.assertIn("only for pi agents", self.ap.run("run", "zc", stdin=b"x", check=False).stderr)
        self.assertIn("needs a terminal", self.ap.run("attach", "ws", check=False).stderr)

    def test_run_in_repo(self):
        # --in <repo>: pi starts in /workspace/<repo> (ADR 0026); the name is checked like any other, and the
        # directory must exist in the container
        for args in (("--in", "trellis"), ("--json", "--in", "trellis"), ("--in", "trellis", "--json")):
            with self.subTest(args=args):
                m = self.ap.mark()
                self.ap.run("run", "ws", *args, stdin=b"do a thing", check=True)
                check, run = self.ap.docker("exec", m)
                self.assertEqual(check.args, ["exec", "pi-ws", "test", "-d", "/workspace/trellis"])
                mode = ["--mode", "json"] if "--json" in args else ["--print"]
                self.assertEqual(run.args, ["exec", "-i", "-w", "/workspace/trellis", "pi-ws", "trellis-pi",
                                            *mode])
        for args, msg in ((("--in",), "usage"), (("--in", "../etc"), "invalid name"),
                          (("--in", "Repo"), "invalid name"), (("--in", "a b"), "invalid name"),
                          (("--in", "-w"), "invalid name"), (("--in", "x", "--bogus"), "unknown option"),
                          (("--in", "x", "--json", "--in"), "usage"), (("--json", "--json", "--in", "x", "y"), "unknown option")):
            with self.subTest(args=args):
                m = self.ap.mark()
                self.assertIn(msg, self.ap.run("run", "ws", *args, stdin=b"x", check=False).stderr)
                self.assertFalse(self.ap.docker("exec", m))
        self.ap.flag("no-repo-dir")
        m = self.ap.mark()
        p = self.ap.run("run", "ws", "--in", "nothere", stdin=b"x", check=False)
        self.assertIn("has no /workspace/nothere", p.stderr)
        self.assertEqual(len(self.ap.docker("exec", m)), 1)   # only the check; pi never started

    def test_run_with_an_id(self):
        # ADR 0042: images/pi/trellis-run attaches to (and starts once) a run that outlives its reader
        for args, want in ((("--json", "--id", "r7k2m9"), ["trellis-run", "attach", "r7k2m9", "1", "ws"]),
                           (("--json", "--id", "r7k2m9", "--from", "42"), ["trellis-run", "attach", "r7k2m9", "42", "ws"])):
            with self.subTest(args=args):
                m = self.ap.mark()
                self.ap.run("run", "ws", *args, stdin=b"do a thing", check=True)
                self.assertEqual(self.ap.docker("exec", m)[-1].args, ["exec", "-i", "pi-ws", *want])
        m = self.ap.mark()
        self.ap.run("run", "ws", "--json", "--id", "r1", "--in", "trellis", stdin=b"x", check=True)
        self.assertEqual(self.ap.docker("exec", m)[-1].args,
                         ["exec", "-i", "-w", "/workspace/trellis", "pi-ws", "trellis-run", "attach", "r1", "1", "ws"])
        m = self.ap.mark()
        self.ap.run("run", "ws", "--id", "r1", "--cancel", check=True)
        self.assertEqual(self.ap.docker("exec", m)[-1].args, ["exec", "pi-ws", "trellis-run", "cancel", "r1"])
        for args, msg in ((("--id", "r1"), "--id needs --json"), (("--json", "--from", "2"), "need --id"),
                          (("--cancel",), "need --id"), (("--json", "--id", "R1"), "invalid run id"),
                          (("--json", "--id", "a" * 33), "invalid run id"), (("--json", "--id", "../x"), "invalid run id"),
                          (("--json", "--id", "r1", "--from", "0"), "invalid --from"),
                          (("--json", "--id", "r1", "--from", "-1"), "invalid --from"),
                          (("--json", "--id", "r1", "--from", "1x"), "invalid --from"),
                          (("--json", "--id", "r1", "--cancel"), "usage"), (("--id", "r1", "--cancel", "--in", "x"), "usage"),
                          (("--json", "--id"), "usage")):
            with self.subTest(args=args):
                m = self.ap.mark()
                self.assertIn(msg, self.ap.run("run", "ws", *args, stdin=b"x", check=False).stderr)
                self.assertFalse(self.ap.docker("exec", m))

    def test_push_to_stopped_agent(self):
        self.ap.set_container("pi-ws", running=False)
        self.assertIn("isn't running", self.ap.run("push", "ws", stdin=b"x", check=False).stderr)

    def test_status_and_ps(self):
        log = '{"time":"2099-01-01T00:00:00Z","agentgateway.user":"ws","gen_ai.operation.name":"chat",' \
              '"http.status":200,"gen_ai.usage.input_tokens":10,"gen_ai.usage.output_tokens":5,' \
              '"agw.ai.usage.cost.total":0.5}\n'
        (self.ap.state / "gateway-log").write_text(log)
        p = self.ap.run("ps", check=True)
        self.assertRegex(p.stdout, r"\nws\s+pi\s+")
        self.assertIn("$0.50", p.stdout)
        self.ap.run("status", check=True)


class Status(TrellisCase):
    """status --json: the machine-readable contract the broker relies on (ADR 0028, 0032)."""

    def setUp(self):
        super().setUp()
        self.up()
        self.ap.run("spawn", "pi-web", "pw", check=True)
        self.ap.run("spawn", "web", "zz", check=True)

    def status(self):
        p = self.ap.run("status", "--json", check=True)
        return json.loads(p.stdout)

    def test_json(self):
        self.ap.set_container("zc-zz", running=False)
        (self.ap.agents / "half").mkdir()                  # a spawn that failed early: no token, no profile
        s = self.status()
        self.assertEqual(s["schema"], 1)
        self.assertIs(s["killed"], False)
        self.assertIsNone(s["killed_since"])
        self.assertEqual(s["services"], {"gateway": {"unit": "active"}, "resolver": {"unit": "active"}})
        self.assertEqual(s["profiles"], sorted(p.stem for p in (REPO / "profiles").glob("*.yaml")))
        agents = {a["name"]: a for a in s["agents"]}
        self.assertEqual(sorted(agents), ["half", "pw", "zz"])
        self.assertEqual(agents["pw"], {"name": "pw", "kind": "pi", "profile": "pi-web", "complete": True,
                                        "unit": "active", "container": "pi-pw", "state": "running",
                                        "owner": "operator", "grants": {"spawn": [], "spawn_max": 0, "control": [],
                                                                        "git": {}, "notify": False,
                                                                        "tendril": False}, "tags": {}})
        self.assertEqual((agents["zz"]["kind"], agents["zz"]["state"]), ("zeroclaw", "stopped"))
        self.assertEqual((agents["half"]["complete"], agents["half"]["profile"], agents["half"]["state"]),
                         (False, None, "absent"))
        # the name rule trellis enforces, as scripts read it: the same as bin/trellis's own
        bash_re = re.search(r"^NAME_RE='(.*)'$", (REPO / "lib" / "trellis" / "common.sh").read_text(), re.M)
        self.assertEqual(s["name_pattern"], bash_re.group(1))
        # read-only: nothing created, started or stopped
        m = self.ap.mark()
        self.status()
        self.assertFalse([c for c in self.ap.calls(m) if c.prog == "sudo"])
        self.assertFalse([c for c in self.ap.docker(since=m)
                          if c.args[:1] not in (["ps"], ["inspect"]) and c.args[:2] != ["container", "inspect"]])

    def test_claude_token_expiry_warning(self):
        # A setup-token lasts a year (ADR 0034): status warns from day 336 after it was stored.
        tf = self.ap.etc / "secrets" / "claude" / "operator.oauth_token"
        self.assertNotIn("Claude token", self.ap.run("status", check=True).stdout)
        old = time.time() - 340 * 86400
        os.utime(tf, (old, old))
        self.assertIn("the Claude token was stored over 335 days ago", self.ap.run("status", check=True).stdout)
        self.assertNotIn("Claude token", self.ap.run("status", "--json", check=True).stdout)

    def test_killed_and_refusals(self):
        (self.ap.home / "killed").write_text("killed_at=2026-12-14T01:02:03Z\nstopped=pw\n")
        s = self.status()
        self.assertIs(s["killed"], True)
        self.assertEqual(s["killed_since"], "2026-12-14T01:02:03Z")
        self.assertFalse(self.ap.run("status", "--json", check=True).stdout.startswith("***"))
        for args in (("--json", "x"), ("--bogus",), ("x",)):
            with self.subTest(args=args):
                self.assertIn("usage: trellis status [--json]", self.ap.run("status", *args, check=False).stderr)
        self.ap.flag("ps-fails")
        self.assertIn("docker can't be asked", self.ap.run("status", "--json", check=False).stderr)


# Test profiles for a two-level tree: t-boss spawns t-mid, which spawns pi-web; t-boss's control grant names
# ops-*. Both hold exactly pi-web's limits, so each dominates what it spawns.
T_PROFILE = ("kind: pi\nnetwork: web\nmemory: 1g\npids: 512\nmodels: {model: deepseek-v4.1-flash}\n"
             "budget: {usd_per_day: 5, tokens_per_day: 200000000}\n")
T_BOSS = T_PROFILE + 'grants: {spawn: [t-mid, pi-web], spawn_max: 3, control: ["ops-*"], notify: true}\n'
T_MID = T_PROFILE + "grants: {spawn: [pi-web], spawn_max: 2}\n"


class PolicyCase(TrellisCase):
    """trellis --as <agent> (ADR 0032): the broker's calls on an agent's behalf, checked against its grants
    and what it owns."""

    def setUp(self):
        super().setUp()
        self.up()
        self.set_max_agents("10")
        (self.ap.opt / "profiles" / "t-boss.yaml").write_text(T_BOSS)
        (self.ap.opt / "profiles" / "t-mid.yaml").write_text(T_MID)

    def set_max_agents(self, value):
        (self.ap.etc / "site.env").write_text(SITE_ENV + ("" if value is None else f"MAX_AGENTS={value}\n"))

    def as_spawn(self, caller, profile, suffix):
        p = self.ap.run("--as", caller, "spawn", profile, suffix, check=True)
        self.assertEqual(p.stdout, f"{caller}-{suffix}\n")        # the name alone; everything else on stderr
        return p.stdout.strip()

    def refused(self, *args, match, stdin=b"x"):
        """trellis ARGS is a policy refusal: exit 3, `trellis: refused:`, and nothing done."""
        m = self.ap.mark()
        p = self.ap.run(*args, stdin=stdin)
        self.assertEqual(p.returncode, 3, p.stdout + p.stderr)
        self.assertTrue(p.stderr.startswith("trellis: refused: "), p.stderr)
        self.assertIn(match, p.stderr)
        self.assertEqual(p.stdout, "")
        self.assertFalse([c for c in self.ap.calls(m)
                          if c.prog == "sudo" or c.args[:1] in (["create"], ["rm"], ["exec"], ["run"])])
        return p

    def status(self, *caller):
        args = ("--as", caller[0]) if caller else ()
        return json.loads(self.ap.run(*args, "status", "--json", check=True).stdout)


class Principal(PolicyCase):
    """ADR 0040: an identity for --as with a profile's grants and no container, token or gateway key. td holds
    t-boss's: it spawns t-mid (a gardener), which spawns pi-web (a sprout)."""

    def test_a_principal_spawns_and_controls_a_tree(self):
        m = self.ap.mark()
        p = self.ap.run("principal", "add", "td", "t-boss", check=True)
        self.assertIn("principal td added", p.stdout + p.stderr)
        self.assertEqual(sorted(f.name for f in (self.ap.agents / "td").iterdir()), ["owner", "principal", "profile"])
        self.assertFalse([c for c in self.ap.calls(m) if c.prog == "sudo" or c.args[:1] in (["create"], ["run"])])
        self.assertNotIn("td", self.gateway_keys())
        td, = [a for a in self.status()["agents"] if a["name"] == "td"]
        self.assertEqual({k: td[k] for k in ("kind", "profile", "complete", "unit", "container", "state", "owner")},
                         {"kind": "principal", "profile": "t-boss", "complete": True, "unit": "none",
                          "container": None, "state": "absent", "owner": "operator"})
        gardener = self.as_spawn("td", "t-mid", "g1")
        sprout = self.as_spawn(gardener, "pi-web", "s1")
        self.assertEqual(sprout, "td-g1-s1")
        self.assertEqual(sorted(a["name"] for a in self.status("td")["agents"]), ["td", "td-g1", "td-g1-s1"])
        m = self.ap.mark()
        self.ap.run("--as", "td", "run", gardener, stdin=b"wake", check=True)   # it runs what it owns
        self.assertEqual(self.ap.docker("exec", m)[-1].args, ["exec", "-i", "pi-td-g1", "trellis-pi", "--print"])
        self.refused("--as", "td", "run", "td", match="td doesn't control td")
        self.refused("--as", "td", "spawn", "pi-dev", "x", match="td may not spawn pi-dev")
        self.ap.run("destroy", "td", check=True)                                  # and everything it owns
        self.assertEqual([a["name"] for a in self.status()["agents"]], [])
        self.assertFalse((self.ap.agents / "td").exists())

    def test_the_repos_tendril_and_gardener_profiles(self):
        self.set_max_agents(20)
        self.ap.run("principal", "add", "td", "tendril", check=True)
        gardener = self.as_spawn("td", "gardener", "g1")
        for i in range(5):
            self.as_spawn(gardener, ("pi-dev", "pi-claude")[i % 2], f"s{i}")
        self.refused("--as", gardener, "spawn", "pi-dev", "s5", match="spawn_max")
        self.refused("--as", gardener, "spawn", "pi-web", "w", match=f"{gardener} may not spawn pi-web")
        self.refused("--as", "td", "spawn", "pi-lead", "l", match="td may not spawn pi-lead")

    def test_refusals(self):
        self.ap.run("principal", "add", "td", "t-boss", check=True)
        for args, match in ((("principal", "add", "td", "t-boss"), "td already exists"),
                            (("spawn", "pi-web", "td"), "td is a principal"),
                            (("principal", "add", "x", "ghost"), "no such profile: ghost"),
                            (("principal", "add", "Bad", "t-boss"), "invalid name"),
                            (("principal", "add", "operator", "t-boss"), "reserved name"),
                            (("principal", "rm", "td", "t-boss"), "usage: trellis principal add"),
                            (("principal", "add", "td"), "usage: trellis principal add"),
                            (("run", "td"), "run works only for pi agents"),
                            (("recreate", "td"), "no such agent: td")):
            with self.subTest(args=args):
                p = self.ap.run(*args, stdin=b"x", check=False)
                self.assertIn(match, p.stderr)
        self.spawn("pi-web", "plain")
        self.assertIn("plain already exists", self.ap.run("principal", "add", "plain", "t-boss", check=False).stderr)
        self.refused("--as", "plain", "spawn", "t-mid", "x", match="plain may not spawn t-mid")
        # no agent may act on a principal: it is the operator's
        self.refused("--as", "plain", "destroy", "td", match="plain doesn't control td")


class Tags(PolicyCase):
    """ADR 0041: tags at spawn, inherited from the owner, in status --json."""

    def tags(self, name, *caller):
        agent, = [a for a in self.status(*caller)["agents"] if a["name"] == name]
        return agent["tags"]

    def test_tags_are_kept_and_inherited(self):
        self.ap.run("spawn", "t-boss", "boss", "--tag", "goal", "G-12", "--tag", "task", "T-345", check=True)
        self.assertEqual(self.tags("boss"), {"goal": "G-12", "task": "T-345"})
        self.assertEqual((self.ap.agents / "boss" / "tags").read_text(), "goal=G-12\ntask=T-345\n")
        mid = self.as_spawn("boss", "t-mid", "m")                        # inherits both
        self.assertEqual(self.tags(mid, "boss"), {"goal": "G-12", "task": "T-345"})
        p = self.ap.run("--as", mid, "spawn", "pi-web", "s", "--tag", "task", "T-9", "--tag", "role", "fix", check=True)
        self.assertEqual(p.stdout, "boss-m-s\n")
        self.assertEqual(self.tags("boss-m-s"), {"goal": "G-12", "task": "T-9", "role": "fix"})   # given ones win
        self.spawn("pi-web", "plain")
        self.assertEqual(self.tags("plain"), {})

    def test_malformed_tags_are_refused_before_docker(self):
        for args, match in ((("--tag", "goal"), "usage: trellis spawn"),
                            (("--tag", "Goal", "G-1"), "invalid tag key"),
                            (("--tag", "goal", "G 1"), "invalid tag value"),
                            (("--tag", "goal", "x" * 65), "invalid tag value"),
                            (("--tag", "k" * 33, "v"), "invalid tag key"),
                            (("--tag", "goal", "a", "--tag", "goal", "b"), "tag goal given twice"),
                            (("--tag", "goal", "G=1"), "invalid tag value"),
                            (("--label", "goal", "G-1"), "usage: trellis spawn"),
                            (tuple(a for i in range(9) for a in ("--tag", f"k{i}", "v")), "at most 8")):
            with self.subTest(args=args):
                m = self.ap.mark()
                p = self.ap.run("spawn", "pi-web", "x", *args, check=False)
                self.assertIn(match, p.stderr)
                self.assertFalse(self.ap.docker("create", m) + self.ap.docker("run", m))
                self.assertFalse((self.ap.agents / "x").exists())
        self.ap.run("spawn", "t-boss", "boss", check=True)
        p = self.ap.run("--as", "boss", "spawn", "t-mid", "m", "--tag", "goal", "G 1", check=False)
        self.assertIn("invalid tag value", p.stderr)
        self.assertFalse((self.ap.agents / "boss-m").exists())


class AsAgent(PolicyCase):
    """lead: the operator's pi-lead agent."""

    def setUp(self):
        super().setUp()
        self.spawn("pi-lead", "lead")

    def test_spawn_by_an_agent(self):
        p = self.ap.run("--as", "lead", "spawn", "pi-dev", "impl", check=True)
        self.assertEqual(p.stdout, "lead-impl\n")
        self.assertIn("agent lead-impl up", p.stderr)
        self.assertIn("lead-impl", self.gateway_keys())
        self.assertIn("trellis-pi@lead-impl.service", self.ap.units())
        agents = {a["name"]: a for a in self.status()["agents"]}
        self.assertEqual((agents["lead-impl"]["owner"], agents["lead-impl"]["profile"]), ("lead", "pi-dev"))
        self.assertEqual(agents["lead"]["owner"], "operator")
        self.assertEqual(agents["lead"]["grants"], {"spawn": ["pi-dev", "pi-claude"], "spawn_max": 3, "control": [],
                                                    "git": {"pergola": "merge"}, "notify": True, "tendril": False})
        # what it owns, it controls
        m = self.ap.mark()
        self.ap.run("--as", "lead", "run", "lead-impl", stdin=b"do it", check=True)
        self.assertEqual(self.ap.docker("exec", m)[-1].args, ["exec", "-i", "pi-lead-impl", "trellis-pi", "--print"])
        self.ap.run("--as", "lead", "destroy", "lead-impl", check=True)
        self.assertFalse((self.ap.agents / "lead-impl").exists())
        self.assertNotIn("lead-impl", self.gateway_keys())

    def test_refusals(self):
        self.spawn("pi-web", "plain")
        self.as_spawn("lead", "pi-dev", "impl")
        for sub in ("ps", "recreate", "logs", "diag", "attach", "push", "pull", "up", "down", "reload", "kill-all",
                    "resume", "frobnicate", "--json"):
            with self.subTest(sub=sub):
                self.refused("--as", "lead", sub, "lead-impl", match=f"{sub} isn't allowed with --as")
        for args, match in ((("--as", "ghost", "status", "--json"), "no such agent: ghost"),
                            (("--as", "lead", "spawn", "pi-web", "w"), "lead may not spawn pi-web"),
                            (("--as", "plain", "spawn", "pi-dev", "x"), "plain may not spawn pi-dev (its grants.spawn: none)"),
                            (("--as", "plain", "notify"), "plain has no notify grant"),
                            (("--as", "lead", "run", "plain"), "lead doesn't control plain"),
                            (("--as", "lead", "destroy", "plain"), "lead doesn't control plain"),
                            (("--as", "lead", "bundle-in", "plain", "repo"), "lead doesn't control plain"),
                            (("--as", "lead", "bundle-out", "plain", "repo"), "lead doesn't control plain"),
                            (("--as", "lead", "run", "lead"), "lead doesn't control lead"),       # itself: only bundles
                            (("--as", "lead", "destroy", "lead"), "lead doesn't control lead"),
                            (("--as", "lead-impl", "run", "lead"), "lead-impl doesn't control lead"),   # nor its owner
                            (("--as", "lead", "run", "ghost"), "lead doesn't control ghost")):
            with self.subTest(args=args):
                self.refused(*args, match=match)
        self.assertEqual(sorted(a["name"] for a in self.status()["agents"]), ["lead", "lead-impl", "plain"])
        m = self.ap.mark()
        for sub, bad in (("run", "../x"), ("destroy", "a" * 32), ("bundle-in", "Bad"), ("bundle-out", ""),
                         ("run", "operator")):
            with self.subTest(sub=sub, target=bad):
                p = self.ap.run("--as", "lead", sub, bad, "repo", stdin=b"x")
                self.assertEqual(p.returncode, 1)
                self.assertRegex(p.stderr, "invalid name|reserved name")
        self.assertFalse([c for c in self.ap.calls(m) if c.prog in ("docker", "sudo")])

    def agent_files(self):
        """Every file under the agents' directory but the agent locks (made on first use, never removed)."""
        return sorted(str(f.relative_to(self.ap.agents)) for f in self.ap.agents.rglob("*")
                      if not f.name.endswith(".lock"))

    def test_no_spawn_onto_a_leftover_directory(self):
        # A kept workspace (destroy --keep-workspace) or what a failed spawn left: an agent may not spawn onto
        # it, which would let it read or wipe the files and take them over. The operator still may.
        self.spawn("pi-web", "lead-kept")
        (self.ap.agents / "lead-kept" / "workspace" / "secret").write_text("the operator's")
        self.ap.run("destroy", "lead-kept", "--keep-workspace", check=True)
        failed = self.ap.agents / "lead-half"
        (failed / "workspace").mkdir(parents=True)
        (failed / "owner").write_text("operator\n")
        for suffix in ("kept", "half"):
            with self.subTest(suffix=suffix):
                before = self.agent_files()
                self.refused("--as", "lead", "spawn", "pi-dev", suffix,
                             match=f"lead-{suffix} is left from an earlier agent")
                self.assertEqual(self.agent_files(), before)
        self.assertEqual((self.ap.agents / "lead-kept" / "workspace" / "secret").read_text(), "the operator's")
        self.assertEqual((failed / "owner").read_text(), "operator\n")
        p = self.ap.run("spawn", "pi-dev", "lead-kept", check=True)
        self.assertIn("reusing the kept workspace", p.stdout)

    def test_bundles_in_and_out_of_itself(self):
        m = self.ap.mark()
        self.ap.run("--as", "lead", "bundle-in", "lead", "repo", stdin=b"bundle", check=True)
        self.ap.run("--as", "lead", "bundle-out", "lead", "repo", check=True)
        self.assertEqual([c.args[:3] for c in self.ap.docker("exec", m)],
                         [["exec", "-i", "pi-lead"], ["exec", "pi-lead", "sh"]])

    def test_names(self):
        longest = "x" * (31 - len("lead-"))
        self.assertEqual(self.as_spawn("lead", "pi-dev", longest), f"lead-{longest}")
        self.spawn("pi-web", "lead-taken")               # the operator's names are used as given
        m = self.ap.mark()
        p = self.ap.run("--as", "lead", "spawn", "pi-dev", longest + "y")
        self.assertEqual(p.returncode, 1)
        self.assertIn(f"lead-{longest}y is over 31 characters", p.stderr)
        for bad in ("Bad", "-x", "a b", "../x", "x;id", ""):
            with self.subTest(suffix=bad):
                p = self.ap.run("--as", "lead", "spawn", "pi-dev", bad)
                self.assertEqual(p.returncode, 1)
                self.assertIn("invalid name suffix", p.stderr)
        self.assertEqual(self.ap.calls(m), [])
        p = self.ap.run("--as", "lead", "spawn", "pi-dev", "taken")
        self.assertIn("agent lead-taken already exists", p.stderr)
        self.assertEqual((self.ap.agents / "lead-taken" / "owner").read_text(), "operator\n")

    def test_spawn_max(self):
        for s in ("a", "b", "c"):
            self.as_spawn("lead", "pi-dev", s)
        p = self.refused("--as", "lead", "spawn", "pi-dev", "d", match="lead already owns 3 live agents")
        self.assertRegex(p.stderr, r"grants.spawn_max: lead-a \(\d+ min old\) lead-b \(\d+ min old\) "
                                   r"lead-c \(\d+ min old\); destroy one first")
        self.assertFalse((self.ap.agents / "lead-d").exists())
        self.ap.run("--as", "lead", "destroy", "lead-b", check=True)
        self.as_spawn("lead", "pi-dev", "d")

    def test_max_agents(self):
        self.set_max_agents("2")                         # lead is live
        self.as_spawn("lead", "pi-dev", "a")
        self.refused("--as", "lead", "spawn", "pi-dev", "b",
                     match="the host has 2 live agents, and MAX_AGENTS (site.env) is 2")
        self.spawn("pi-web", "extra")                    # the operator counts, but is never refused
        self.refused("--as", "lead", "spawn", "pi-dev", "b", match="the host has 3 live agents")
        for value in (None, "", "0", "six", "1000"):
            with self.subTest(MAX_AGENTS=value):
                self.set_max_agents(value)
                m = self.ap.mark()
                p = self.ap.run("--as", "lead", "spawn", "pi-dev", "b")
                self.assertEqual(p.returncode, 1)
                self.assertIn("MAX_AGENTS in", p.stderr)
                self.assertFalse(self.ap.docker("create", m))

    def test_kill_switch(self):
        (self.ap.home / "killed").write_text("killed_at=2026-12-14T01:02:03Z\n")
        for args in (("status", "--json"), ("spawn", "pi-dev", "x"), ("notify",)):
            with self.subTest(args=args):
                self.refused("--as", "lead", *args, match="the kill switch is set")

    def test_control_grant_reaches_only_dominated_agents(self):
        self.spawn("t-boss", "boss")                      # its control grant names ops-*
        self.spawn("pi-web", "ops-1")
        self.spawn("pi-claude", "ops-big")
        self.ap.run("--as", "boss", "run", "ops-1", stdin=b"x", check=True)
        for sub in ("run", "destroy"):
            with self.subTest(sub=sub):
                self.refused("--as", "boss", sub, "ops-big",
                             match="boss's control grant names ops-big, but profile pi-claude holds more power than "
                                   "t-boss on: claude_code, memory, pids, budget.usd_per_day, budget.tokens_per_day")
        self.ap.run("--as", "boss", "destroy", "ops-1", check=True)
        self.assertFalse((self.ap.agents / "ops-1").exists())

    def test_notify_says_which_agent_sent_it(self):
        self.ap.run("--as", "lead", "notify", stdin=b"merged #12\n", check=True)
        _, body = (self.ap.state / "notify.stdin").read_bytes().split(b"\n", 1)
        self.assertEqual(json.loads(body)["text"], "lead: merged #12")

    def test_usage(self):
        m = self.ap.mark()
        for args in (("--as",), ("--as", "lead")):
            with self.subTest(args=args):
                p = self.ap.run(*args)
                self.assertEqual(p.returncode, 2)
                self.assertIn("usage: trellis [--as <agent>]", p.stderr)
        p = self.ap.run("--as", "lead", "spawn", "pi-dev")
        self.assertIn("usage: trellis --as <agent> spawn <profile> <suffix>", p.stderr)
        self.assertFalse([c for c in self.ap.calls(m) if c.prog in ("docker", "sudo")])


class Ownership(PolicyCase):
    """boss, the operator's t-boss agent, owns boss-m and boss-w2; boss-m owns boss-m-w. ops-1, the operator's
    pi-web agent, is named by boss's control grant (ops-*)."""
    TREE = ["boss", "boss-m", "boss-m-w", "boss-w2"]

    def setUp(self):
        super().setUp()
        self.spawn("t-boss", "boss")
        self.as_spawn("boss", "t-mid", "m")
        self.as_spawn("boss-m", "pi-web", "w")
        self.as_spawn("boss", "pi-web", "w2")
        self.spawn("pi-web", "ops-1")

    def test_owner_sees_and_controls_what_it_owns(self):
        self.assertEqual({a["name"]: a["owner"] for a in self.status("boss")["agents"]},
                         {"boss": "operator", "boss-m": "boss", "boss-m-w": "boss-m", "boss-w2": "boss",
                          "ops-1": "operator"})                      # ops-1: named by boss's control grant
        self.assertEqual([a["name"] for a in self.status("boss-m")["agents"]], ["boss-m", "boss-m-w"])
        self.assertEqual([a["name"] for a in self.status("ops-1")["agents"]], ["ops-1"])
        self.assertEqual(len(self.status()["agents"]), 5)
        p = self.ap.run("--as", "boss", "status")
        self.assertEqual(p.returncode, 1)
        self.assertIn("usage: trellis --as <agent> status --json", p.stderr)
        for caller in ("boss", "boss-m"):
            with self.subTest(caller=caller):
                m = self.ap.mark()
                self.ap.run("--as", caller, "run", "boss-m-w", stdin=b"x", check=True)
                self.assertEqual(self.ap.docker("exec", m)[-1].args[2], "pi-boss-m-w")
        self.refused("--as", "boss-m", "run", "boss", match="boss-m doesn't control boss")
        self.refused("--as", "boss-m", "run", "boss-w2", match="boss-m doesn't control boss-w2")
        self.refused("--as", "boss-m-w", "destroy", "boss-m", match="boss-m-w doesn't control boss-m")
        # an agent's destroy cascades too
        self.ap.run("--as", "boss", "destroy", "boss-m", check=True)
        self.assertEqual(sorted(a["name"] for a in self.status("boss")["agents"]), ["boss", "boss-w2", "ops-1"])

    def test_destroy_cascades_children_first(self):
        m = self.ap.mark()
        p = self.ap.run("destroy", "boss", check=True)     # the operator's destroy cascades too
        self.assertIn("destroying boss and what it owns, children first: boss-m-w boss-m boss-w2 boss", p.stdout)
        stopped = [c.args[-1] for c in self.ap.calls(m) if c.prog == "sudo" and "disable" in c.args]
        self.assertEqual(stopped, [f"trellis-pi@{n}.service" for n in ("boss-m-w", "boss-m", "boss-w2", "boss")])
        for n in self.TREE:
            self.assertFalse((self.ap.agents / n).exists(), n)
            self.assertNotIn(n, self.gateway_keys())
        self.assertEqual(sorted(self.gateway_keys()), ["ops-1"])

    def test_destroy_stops_at_a_busy_agent_and_reruns(self):
        holder = self.hold_lock(self.ap.agents / ".boss-m-w.lock", 60)
        m = self.ap.mark()
        p = self.ap.run("destroy", "boss", check=False)
        self.assertIn("is working on agent boss-m-w", p.stderr)
        self.assertFalse([c for c in self.ap.calls(m) if c.prog == "sudo" or c.args[:1] == ["rm"]])
        self.assertEqual(sorted(self.gateway_keys()), self.TREE + ["ops-1"])
        # The tree is marked as being destroyed: none of it may act until the destroy is rerun.
        for caller in self.TREE:
            with self.subTest(caller=caller):
                self.refused("--as", caller, "status", "--json", match=f"{caller} is being destroyed")
        holder.kill()
        holder.wait()
        self.ap.run("destroy", "boss", check=True)
        self.assertEqual(sorted(self.gateway_keys()), ["ops-1"])
        self.assertFalse([n for n in self.TREE if (self.ap.agents / n).exists()])



class Reload(TrellisCase):
    def setUp(self):
        super().setUp()
        self.up()

    def test_reload_unchanged(self):
        m = self.ap.mark()
        p = self.ap.run("reload", check=True)
        self.assertIn("reloaded", p.stdout)
        self.assertNotIn("config: section changed", p.stdout)
        self.assertTrue([c for c in self.ap.docker("exec", m) if c.args[:3] == ["exec", "-i", "tr-gateway"]])

    def test_reload_with_more_log_after_the_reload_line(self):
        # grep -q would exit at the match, and docker logs' SIGPIPE would fail the pipeline under pipefail.
        (self.ap.state / "gateway-log-after").write_text("2026-12-14T10:00:01Z info request served\n" * 20000)
        self.assertIn("reloaded", self.ap.run("reload", check=True).stdout)

    def test_reload_reports_config_section_change(self):
        cfg = self.ap.gw_dir / "config.yaml"
        cfg.write_text(cfg.read_text().replace("format: json", "format: text"))
        p = self.ap.run("reload", check=True)
        self.assertIn("config: section changed", p.stdout)
        self.assertIn("format: json", cfg.read_text())

    def test_reload_ignores_model_catalog_changes(self):
        cfg = self.ap.gw_dir / "config.yaml"
        cfg.write_text(re.sub(r"(?m)^  modelCatalog: .*$", "  modelCatalog: []", cfg.read_text()))
        p = self.ap.run("reload", check=True)
        self.assertNotIn("config: section changed", p.stdout)

    def test_reload_gateway_down(self):
        self.ap.set_container("tr-gateway", running=False)
        (self.ap.gw_dir / "config.yaml").unlink()
        m = self.ap.mark()
        p = self.ap.run("reload", check=True)
        self.assertIn("isn't running", p.stdout)
        self.assertTrue((self.ap.gw_dir / "config.yaml").exists())
        self.assertFalse(self.ap.docker("exec", m))

    def test_reload_failures(self):
        cfg = self.ap.gw_dir / "config.yaml"
        before = cfg.read_text()
        self.ap.flag("fail-validate")
        p = self.ap.run("reload", check=False)
        self.assertIn("failed validation", p.stderr)
        self.assertEqual(cfg.read_text(), before)
        self.ap.flag("fail-validate", False)
        self.ap.flag("no-reload")
        p = self.ap.run("reload", check=False)
        self.assertIn("didn't reload its config", p.stderr)
        self.assertEqual(self.ap.run("reload", "now", check=False).returncode, 1)


class StubLog(unittest.TestCase):
    """The stubs' call log, which the checks after every trellis test read. trellis runs stubs in parallel
    (kill-all's `sudo systemctl disable`), so concurrent calls must each get a record of their own."""

    def test_concurrent_calls_are_all_recorded(self):
        ap = TrellisEnv()
        self.addCleanup(ap.cleanup)
        # different lengths: an overwritten record would keep the tail of the longer one
        want = [["sudo", "-n", "true", "x" * (i + 1)] for i in range(40)]
        procs = [subprocess.Popen([str(STUBS / "sudo"), *argv[1:]], env=ap.env()) for argv in want]
        self.assertEqual([p.wait(timeout=60) for p in procs], [0] * len(want))
        calls = ap.calls()
        self.assertEqual([c.seq for c in calls], list(range(1, len(want) + 1)))
        self.assertCountEqual([c.argv for c in calls], want)


class Notify(TrellisCase):
    """trellis notify (ADR 0029): the message goes on stdin to a fixed command in the gateway's container."""

    def setUp(self):
        super().setUp()
        self.up()

    def sent(self):
        key, body = (self.ap.state / "notify.stdin").read_bytes().split(b"\n", 1)
        return key.decode(), json.loads(body)

    def test_notify(self):
        key = (self.ap.gw_dir / "notify_key").read_text()
        self.assertRegex(key, r"^[0-9a-f]{64}$")
        self.assertEqual(self.ap.gw_dir.stat().st_mode & 0o777, 0o700)
        self.assertEqual((self.ap.gw_dir / "notify_key").stat().st_mode & 0o077, 0)
        cfg = yaml.safe_load((self.ap.gw_dir / "config.yaml").read_text())
        self.assertEqual(cfg["gateways"]["notify"]["apiKey"]["keys"][0]["key"], key)
        m = self.ap.mark()
        p = self.ap.run("notify", stdin="issue tr-1: merged\n\x1b]0;title\x07abc..def\n".encode(), check=True)
        self.assertIn("notified", p.stdout)
        self.assertEqual(self.sent(), (key, {"chat_id": 123456789, "text": "issue tr-1: merged\n]0;titleabc..def"}))
        execs = self.ap.docker("exec", m)
        self.assertEqual(len(execs), 1)
        e = execs[0].args
        self.assertEqual(e[:5], ["exec", "-i", "tr-gateway", "sh", "-c"])
        self.assertEqual(len(e), 6)
        self.assertIn("http://127.0.0.1:4101/sendMessage", e[5])
        self.assertNotIn("issue tr-1", e[5])
        # the bot token is never read for this: no docker call carries it, by value or by name
        for c in self.ap.calls(m):
            self.assertNotIn("TELEGRAM_BOT_TOKEN", c.env)
        # a reload keeps the key
        self.ap.run("reload", check=True)
        self.assertEqual((self.ap.gw_dir / "notify_key").read_text(), key)

    def test_refusals(self):
        for stdin, match in ((b"", "empty"), (b"x" * 2001, "longer than 2000"), (b"\xff", "UTF-8")):
            with self.subTest(stdin=stdin[:5]):
                m = self.ap.mark()
                p = self.ap.run("notify", stdin=stdin, check=False)
                self.assertIn(match, p.stderr)
                self.assertIn("nothing sent", p.stderr)
                self.assertEqual(self.ap.docker("exec", m), [])
        p = self.ap.run("notify", "extra", stdin=b"hi", check=False)
        self.assertIn("usage: trellis notify < message", p.stderr)
        self.ap.flag("notify-fails")
        p = self.ap.run("notify", stdin=b"hi", check=False)
        self.assertIn("sending failed", p.stderr)
        self.ap.flag("notify-fails", False)
        self.ap.set_container("tr-gateway", running=False)
        p = self.ap.run("notify", stdin=b"hi", check=False)
        self.assertIn("the gateway isn't running", p.stderr)

    def test_refuses_a_terminal(self):
        rc, _, err = run_pty([str(self.ap.opt / "bin" / "trellis"), "notify"], self.ap.env(), stdout_tty=False)
        self.assertEqual(rc, 1)
        self.assertIn("give the message on stdin", err)

    def test_kill_switch(self):
        self.ap.run("kill-all", check=True)
        m = self.ap.mark()
        p = self.ap.run("notify", stdin=b"hi", check=False)
        self.assertIn("the kill switch is set", p.stderr)
        self.assertEqual(self.ap.docker(since=m), [])
        # deny-all has no notify listener either (ADR 0023)
        self.assertNotIn("4101", (self.ap.gw_dir / "config.yaml").read_text())
        self.ap.run("resume", check=True)
        self.ap.run("notify", stdin=b"hi", check=True)


GH_TOKEN = "ghs_" + "T0k-x.y" * 55  # an installation token, as GitHub would answer


class GitHub(TrellisCase):
    """ADR 0032 step 4: the gateway's certificate, what an agent with a git grant gets, and github-token."""

    def site(self, **values):
        text = (self.ap.etc / "site.env").read_text()
        text += "".join(f"{k}={v}\n" for k, v in values.items())
        (self.ap.etc / "site.env").write_text(text)

    def app_key(self):
        """A real RSA key at secrets/github/app.pem (signing runs openssl for real)."""
        d = self.ap.etc / "secrets" / "github"
        d.mkdir(exist_ok=True)
        subprocess.run(["openssl", "genpkey", "-algorithm", "RSA", "-pkeyopt", "rsa_keygen_bits:2048",
                        "-out", str(d / "app.pem")], check=True, capture_output=True)
        return d / "app.pem"

    def test_up_makes_the_certificate(self):
        self.up()
        tls = self.ap.gw_dir / "tls"
        ca = tls / "ca" / "gateway-ca.pem"
        subprocess.run(["openssl", "verify", "-CAfile", str(ca), str(tls / "gateway.crt")], check=True,
                       capture_output=True)
        self.assertEqual((tls / "gateway.key").stat().st_mode & 0o777, 0o600)
        self.assertEqual(tls.stat().st_mode & 0o777, 0o700)
        self.assertEqual((tls / "ca").stat().st_mode & 0o777, 0o755)
        self.assertFalse((self.ap.gw_dir / "tls.new").exists())
        # kept on later applies
        before = (tls / "gateway.crt").read_bytes()
        self.ap.run("reload", check=True)
        self.assertEqual((tls / "gateway.crt").read_bytes(), before)
        # a broken one is replaced
        (tls / "gateway.crt").write_text("junk\n")
        self.ap.run("reload", check=True)
        self.assertNotEqual((tls / "gateway.crt").read_bytes(), before)
        # validation runs through the image's wrapper, which makes the token files the config names
        validate = [c for c in self.ap.docker("run") if "--validate-only" in c.argv][-1]
        self.assertEqual(opt(validate.argv, "--entrypoint"), ["gateway-start"])
        # no App configured: no token minted, nothing sent anywhere
        self.assertFalse([c for c in self.ap.calls() if c.prog == "curl"])

    def test_agent_flags(self):
        # pi-lead grants git: it gets the CA, gh's and git's settings, its own token by name only; others nothing
        self.up()
        self.spawn("pi-lead", "lead")
        self.spawn("pi-web", "plain")
        lead, = self.creates("pi-lead")
        plain, = self.creates("pi-plain")
        tok = (self.ap.agents / "lead" / "token").read_text().strip()
        self.assertEqual([m for m in opt(lead.argv, "-v") if "gateway-ca" in m],
                         [f"{self.ap.gw_dir}/tls/ca:/etc/trellis/gateway-ca:ro"])
        env = opt(lead.argv, "-e")
        for want in ("GH_HOST=gateway:4200", "GH_ENTERPRISE_TOKEN", "GIT_CONFIG_COUNT=3",
                     "SSL_CERT_DIR=/etc/trellis/gateway-ca:/etc/ssl/certs",
                     "NODE_EXTRA_CA_CERTS=/etc/trellis/gateway-ca/gateway-ca.pem",
                     "GIT_CONFIG_KEY_0=url.https://gateway:4200/.insteadOf", "GIT_CONFIG_VALUE_0=https://github.com/",
                     "GIT_CONFIG_KEY_2=http.https://gateway:4200/.extraHeader", "GIT_CONFIG_VALUE_2"):
            self.assertIn(want, env)
        self.assertEqual(lead.env["GH_ENTERPRISE_TOKEN"], tok)
        self.assertEqual(lead.env["GIT_CONFIG_VALUE_2"],
                         "Authorization: Basic " + base64.b64encode(f"x-access-token:{tok}".encode()).decode())
        self.assertNotIn(tok, "\0".join(lead.argv))
        self.assertFalse([a for a in plain.argv if "gateway-ca" in a or "GH_" in a or "GIT_CONFIG" in a])
        self.assertNotIn("GH_ENTERPRISE_TOKEN", plain.env)
        # the gateway: lead's two keys on the GitHub listener, plain's none
        cfg = yaml.safe_load((self.ap.gw_dir / "config.yaml").read_text())
        self.assertEqual({k["metadata"]["user"] for k in cfg["gateways"]["github"]["apiKey"]["keys"]}, {"lead"})
        # a recreate keeps them
        m = self.ap.mark()
        self.ap.run("recreate", "lead", check=True)
        again, = self.creates("pi-lead", m)
        self.assertEqual(again.env["GH_ENTERPRISE_TOKEN"], tok)

    def test_unmapped_repo_refuses_spawn(self):
        self.up()
        text = (self.ap.etc / "site.env").read_text().replace('GITHUB_REPOS="pergola=acme/pergola"',
                                                               'GITHUB_REPOS="other=acme/other"')
        (self.ap.etc / "site.env").write_text(text)
        m = self.ap.mark()
        p = self.ap.run("spawn", "pi-lead", "lead", check=False)
        self.assertIn("grants git on pergola, which isn't in GITHUB_REPOS", p.stderr)
        self.assertEqual(self.creates("pi-lead", m), [])

    def unmap_trellis(self):
        text = (self.ap.etc / "site.env").read_text().replace('GITHUB_REPOS="pergola=acme/pergola"',
                                                               'GITHUB_REPOS="other=acme/other"')
        (self.ap.etc / "site.env").write_text(text)

    def test_unmapped_repo_refuses_recreate(self):
        self.up()
        self.spawn("pi-lead", "lead")
        self.unmap_trellis()
        m = self.ap.mark()
        p = self.ap.run("recreate", "lead", check=False)
        self.assertIn("grants git on pergola, which isn't in GITHUB_REPOS", p.stderr)
        self.assertEqual(self.creates("pi-lead", m), [])

    def test_unmapped_repo_does_not_block_other_agents(self):
        # GITHUB_REPOS loses a repo a live agent's grant names: that agent's GitHub rules are left out with a
        # warning, and every other render still works: destroying another agent revokes its key, and resume.
        self.up()
        self.spawn("pi-lead", "lead")
        self.spawn("pi-web", "plain")
        self.unmap_trellis()
        p = self.ap.run("destroy", "plain", check=True)
        self.assertIn("gateway key for plain revoked", p.stdout)
        self.assertIn("agent lead's profile pi-lead grants git on pergola, which isn't in GITHUB_REPOS", p.stderr)
        self.assertEqual(sorted(self.gateway_keys()), ["lead"])
        cfg = yaml.safe_load((self.ap.gw_dir / "config.yaml").read_text())
        self.assertEqual(cfg["gateways"]["github"]["apiKey"]["keys"], [])
        self.ap.run("kill-all", check=True)
        p = self.ap.run("resume", check=True)
        self.assertIn("isn't in GITHUB_REPOS", p.stderr)
        self.assertEqual(sorted(self.gateway_keys()), ["lead"])

    def test_reload_into_a_gateway_without_github(self):
        self.up()
        self.ap.flag("gw-no-github")
        before = (self.ap.gw_dir / "config.yaml").read_text()
        p = self.ap.run("reload", check=False)
        self.assertIn("predates its GitHub listener", p.stderr)
        self.assertIn("trellis up gateway", p.stderr)
        self.assertEqual((self.ap.gw_dir / "config.yaml").read_text(), before)

    def test_github_token(self):
        self.site(GITHUB_APP_ID="12345", GITHUB_INSTALLATION_ID="678")
        self.app_key()
        self.up()
        (self.ap.state / "curl-answer").write_text(json.dumps({"token": GH_TOKEN, "expires_at": "x"}))
        m = self.ap.mark()
        p = self.ap.run("github-token", check=True)
        self.assertIn("the gateway has a new GitHub token", p.stdout)
        curl, = [c for c in self.ap.calls(m) if c.prog == "curl"]
        self.assertEqual(curl.args[-1], "https://api.github.com/app/installations/678/access_tokens")
        self.assertIn("--fail-with-body", curl.args)
        body = json.loads(opt(curl.args, "--data-binary")[0])
        self.assertEqual(body, {"repositories": ["pergola"], "permissions": {
            "contents": "write", "pull_requests": "write", "metadata": "read"}})
        # the JWT reached curl on stdin, never its arguments: RS256, the App as issuer, under 10 minutes
        cfg = (self.ap.state / "curl.stdin").read_text()
        jwt = re.fullmatch(r'header = "Authorization: Bearer ([-\w]+)\.([-\w]+)\.([-\w]+)"\n', cfg)
        self.assertTrue(jwt, cfg)
        dec = lambda part: json.loads(base64.urlsafe_b64decode(part + "=" * (-len(part) % 4)))
        self.assertEqual(dec(jwt[1]), {"alg": "RS256", "typ": "JWT"})
        claims = dec(jwt[2])
        self.assertEqual(claims["iss"], "12345")
        self.assertEqual(claims["exp"] - claims["iat"], 600)
        self.assertLessEqual(abs(claims["iat"] + 60 - time.time()), 30)
        self.assertEqual(len(base64.urlsafe_b64decode(jwt[3] + "==")), 256)   # an RSA-2048 signature
        for c in self.ap.calls(m):
            self.assertNotIn(jwt[3], "\0".join(c.argv))
        # the token and git's Basic value reached the gateway on stdin, into its tmpfs, never an argument
        self.assertEqual((self.ap.state / "github.stdin").read_text(),
                         f"{GH_TOKEN}\n{base64.b64encode(f'x-access-token:{GH_TOKEN}'.encode()).decode()}\n")
        ex, = self.ap.docker("exec", m)
        self.assertEqual(ex.args[:5], ["exec", "-i", "tr-gateway", "sh", "-c"])
        self.assertIn("/tmp/github/api_token", ex.args[5])
        for c in self.ap.calls():
            self.assertNotIn(GH_TOKEN, "\0".join(c.argv) + "\0".join(c.env.values()))
        self.assertFalse([f for f in self.ap.root.rglob("*") if f.is_file() and f.name not in ("curl-answer", "github.stdin")
                          and GH_TOKEN.encode() in f.read_bytes()])
        # up gateway mints one for the new container
        m = self.ap.mark()
        self.ap.run("up", "gateway", check=True)
        self.assertEqual(len([c for c in self.ap.calls(m) if c.prog == "curl"]), 1)
        self.assertEqual(len([c for c in self.ap.docker("exec", m) if "/tmp/github/api_token" in c.args[-1]]), 1)

    def test_github_token_failures_notify(self):
        self.site(GITHUB_APP_ID="12345", GITHUB_INSTALLATION_ID="678")
        self.app_key()
        self.up()
        (self.ap.state / "curl-answer").write_text(json.dumps({"message": "Bad credentials"}))
        self.ap.flag("curl-http-error")
        m = self.ap.mark()
        p = self.ap.run("github-token", check=False)
        self.assertIn("Bad credentials", p.stderr)
        self.assertIn("github-token failed", p.stderr)
        self.assertFalse((self.ap.state / "github.stdin").exists())
        key, body = (self.ap.state / "notify.stdin").read_bytes().split(b"\n", 1)
        self.assertIn("trellis github-token failed", json.loads(body)["text"])
        # a writing failure in the gateway: refused, notified
        self.ap.flag("curl-http-error", False)
        (self.ap.state / "curl-answer").write_text(json.dumps({"token": GH_TOKEN}))
        self.ap.flag("github-write-fails")
        (self.ap.state / "notify.stdin").unlink()
        self.ap.run("github-token", check=False)
        self.assertTrue((self.ap.state / "notify.stdin").exists())
        self.ap.flag("github-write-fails", False)
        # bad site config or key: refused before any request
        for values, match in (({"GITHUB_APP_ID": "x1"}, "GITHUB_APP_ID"), ({"GITHUB_INSTALLATION_ID": ""}, "GITHUB_INSTALLATION_ID")):
            with self.subTest(values=values):
                saved = (self.ap.etc / "site.env").read_text()
                self.site(**values)
                m = self.ap.mark()
                p = self.ap.run("github-token", check=False)
                self.assertIn(match, p.stderr)
                self.assertFalse([c for c in self.ap.calls(m) if c.prog == "curl"])
                (self.ap.etc / "site.env").write_text(saved)
        (self.ap.etc / "secrets" / "github" / "app.pem").unlink()
        p = self.ap.run("github-token", check=False)
        self.assertIn("can't read the GitHub App's key", p.stderr)
        p = self.ap.run("github-token", "x", check=False)
        self.assertIn("usage: trellis github-token", p.stderr)

    def test_github_token_kill_switch(self):
        self.site(GITHUB_APP_ID="12345", GITHUB_INSTALLATION_ID="678")
        self.app_key()
        self.up()
        self.ap.run("kill-all", check=True)
        m = self.ap.mark()
        p = self.ap.run("github-token", check=True)
        self.assertIn("the kill switch is set", p.stdout)
        self.assertEqual(self.ap.calls(m), [])


class KillAll(TrellisCase):
    """kill-all and resume (ADR 0023)."""

    def setUp(self):
        super().setUp()
        self.up()
        self.ap.run("spawn", "pi-web", "pw", check=True)
        self.ap.run("spawn", "web", "zz", check=True)
        self.marker = self.ap.home / "killed"

    def running(self):
        return {n for n, r in self.ap.containers().items() if r == "true"}

    def test_kill_all_and_resume(self):
        self.assertEqual(self.running(), {"tr-gateway", "tr-dns", "pi-pw", "zc-zz"})
        p = self.ap.run("kill-all", check=True)
        self.assertIn("KILLED", p.stdout)
        marker = self.marker.read_text().splitlines()
        self.assertRegex(marker[0], r"^killed_at=\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$")
        self.assertEqual(sorted(marker[1:]), ["stopped=pw", "stopped=zz"])
        self.assertEqual(self.running(), {"tr-dns"})          # every agent and the gateway, not the resolver
        self.assertEqual(self.ap.units(), {"trellis-resolver.service"})
        self.assertEqual((self.ap.gw_dir / "config.yaml").read_text(),
                         (REPO / "gateway" / "deny-all.yaml").read_text())
        kills = [c.args for c in self.ap.docker("kill")]
        self.assertEqual(sorted(kills[0][1:]), ["pi-pw", "tr-gateway", "zc-zz"])

        # while killed
        for args, what in ((("spawn", "pi-web", "new"), "spawn"), (("recreate", "pw"), "recreate"),
                           (("up", "gateway"), "up gateway"), (("up",), "up gateway")):
            with self.subTest(args=args):
                m = self.ap.mark()
                p = self.ap.run(*args, check=False)
                self.assertIn(f"the kill switch is set (trellis kill-all, since", p.stderr)
                self.assertIn(f"{what} refused until: trellis resume", p.stderr)
                self.assertFalse(self.ap.docker("create", m))
                self.assertFalse([c for c in self.ap.calls(m) if c.prog == "sudo"])
        self.ap.run("up", "resolver", check=True)              # the resolver isn't part of the kill
        p = self.ap.run("reload", check=True)
        self.assertIn("deny-all", p.stdout)
        self.assertEqual((self.ap.gw_dir / "config.yaml").read_text(),
                         (REPO / "gateway" / "deny-all.yaml").read_text())
        for cmd in ("status", "ps"):
            with self.subTest(cmd=cmd):
                self.assertTrue(self.ap.run(cmd, check=True).stdout.startswith("*** KILLED since 20"))
        p = self.ap.run("kill-all", check=True)                # rerun: safe, keeps the first time
        self.assertIn("already set", p.stdout)
        self.assertEqual(self.marker.read_text().splitlines()[0], marker[0])

        # resume: the gateway comes back with the normal config; agents stay stopped
        m = self.ap.mark()
        p = self.ap.run("resume", check=True)
        self.assertFalse(self.marker.exists())
        self.assertIn("trellis recreate pw", p.stdout)
        self.assertIn("trellis recreate zz", p.stdout)
        self.assertEqual(len(self.creates("tr-gateway", m)), 1)
        self.assertEqual(self.running(), {"tr-gateway", "tr-dns"})
        self.assertEqual(sorted(self.gateway_keys()), ["pw", "zz"])
        self.assertFalse(self.ap.run("status", check=True).stdout.startswith("***"))
        self.ap.run("recreate", "pw", check=True)
        self.assertIn("nothing to resume", self.ap.run("resume", check=True).stdout)

    def test_resume_refuses_when_config_does_not_render(self):
        self.ap.run("kill-all", check=True)
        (self.ap.agents / "zz" / "profile").write_text("nosuch\n")
        p = self.ap.run("resume", check=False)
        self.assertIn("still killed", p.stderr)
        self.assertTrue(self.marker.exists())

    def test_resume_with_a_warning_that_leaves_every_agent_in(self):
        # No Claude token: the Claude agent stays on the gateway, off the claude-* route (ADR 0034). That
        # warning leaves out no agent, so resume goes ahead and passes it on.
        self.ap.run("spawn", "pi-claude", "cl", check=True)
        self.ap.run("kill-all", check=True)
        (self.ap.etc / "secrets" / "claude" / "operator.oauth_token").unlink()
        p = self.ap.run("resume", check=True)
        self.assertIn("no Claude token for the gateway: agents cl", p.stderr)
        self.assertFalse(self.marker.exists())
        self.assertEqual(sorted(self.gateway_keys()), ["cl", "pw", "zz"])
        self.assertEqual(self.gateway_keys()["cl"]["allowedModels"], ["deepseek-v4.1-flash"])

    def test_kill_all_reports_what_it_could_not_stop(self):
        self.ap.flag("kill-ignored")
        p = self.ap.run("kill-all", check=False)
        self.assertEqual(p.returncode, 1)
        self.assertIn("NOT everything is confirmed stopped", p.stderr)
        self.assertIn("container pi-pw is still running", p.stderr)
        self.assertTrue(self.marker.exists())
        self.ap.flag("kill-ignored", False)
        self.ap.flag("ps-fails")
        p = self.ap.run("kill-all", check=False)
        self.assertEqual(p.returncode, 1)
        self.assertIn("listing containers (is docker up?)", p.stderr)
        # the units are still stopped, found from the agent directories
        self.assertEqual(self.ap.units(), {"trellis-resolver.service"})

    def test_kill_switch_set_during_spawn_or_recreate(self):
        # kill-all lands after the container is created: its unit is never started
        self.ap.flag("kill-on-create")
        for args, unit, what in ((("spawn", "pi-web", "late"), "trellis-pi@late.service", "starting late"),
                                 (("recreate", "zz"), "trellis-agent@zz.service", "starting zz")):
            with self.subTest(args=args):
                if self.marker.exists():
                    self.marker.unlink()
                p = self.ap.run(*args, check=False)
                self.assertIn(f"{what} refused until: trellis resume", p.stderr)
                self.assertNotIn(unit, self.ap.units())


class BundleScripts(unittest.TestCase):
    """The fixed scripts bundle-in and bundle-out run in the agent's container, run here with real git on
    a scratch directory standing in for /workspace (ADR 0020)."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="tr-bundle-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.ws = self.tmp / "workspace"
        self.ws.mkdir()
        self.env = {"PATH": "/usr/bin:/bin", "HOME": str(self.tmp), "GIT_CONFIG_NOSYSTEM": "1",
                    "GIT_AUTHOR_NAME": "op", "GIT_AUTHOR_EMAIL": "op@example.invalid",
                    "GIT_COMMITTER_NAME": "op", "GIT_COMMITTER_EMAIL": "op@example.invalid"}
        self.op = self.tmp / "op"
        self.git(None, "init", "-q", "-b", "main", str(self.op))
        self.commit(self.op, "one")
        self.git(self.op, "branch", "dev")
        self.git(self.op, "tag", "v1")

    def git(self, cwd, *args):
        return subprocess.run(["git", *([] if cwd is None else ["-C", str(cwd)]), *args], env=self.env,
                              capture_output=True, text=True, check=True).stdout

    def commit(self, repo, msg):
        (repo / "f").write_text(msg)
        self.git(repo, "add", "f")
        self.git(repo, "commit", "-q", "-m", msg)

    def script(self, var):
        text = Workspace.bundle_script(var)
        self.assertIn("/workspace", text)
        return text.replace("/workspace", str(self.ws))

    def bundle_in(self, data, repo="repo"):
        return subprocess.run(["sh", "-c", self.script("BUNDLE_IN_SH"), "sh", repo, "dev1"], input=data,
                              env=self.env, capture_output=True, cwd=self.tmp)

    def op_bundle(self):
        return subprocess.run(["git", "-C", str(self.op), "bundle", "create", "-q", "-", "--all"],
                              env=self.env, capture_output=True, check=True).stdout

    def heads(self, repo, prefix):
        out = self.git(repo, "for-each-ref", "--format=%(refname) %(objectname)", prefix)
        return dict(l.split() for l in out.splitlines())

    def test_clone_then_update_only_operator_refs(self):
        p = self.bundle_in(self.op_bundle())
        self.assertEqual(p.returncode, 0, p.stderr)
        r = self.ws / "repo"
        self.assertEqual(self.git(r, "symbolic-ref", "HEAD").strip(), "refs/heads/main")
        self.assertEqual(sorted(self.heads(r, "refs/heads")), ["refs/heads/dev", "refs/heads/main"])
        self.assertEqual(sorted(self.heads(r, "refs/remotes/operator")),
                         ["refs/remotes/operator/dev", "refs/remotes/operator/main"])
        self.assertIn("refs/tags/v1", self.heads(r, "refs/tags"))
        self.assertEqual(self.git(r, "config", "user.name").strip(), "dev1")
        self.assertEqual((r / "f").read_text(), "one")
        # the agent commits; the operator sends a newer main: only refs/remotes/operator/* move
        self.git(r, "-c", "user.name=dev1", "commit", "-q", "--allow-empty", "-m", "agent")
        agent_main = self.heads(r, "refs/heads")["refs/heads/main"]
        self.commit(self.op, "two")
        p = self.bundle_in(self.op_bundle())
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn(b"local branches and working tree untouched", p.stdout)
        self.assertEqual(self.heads(r, "refs/heads")["refs/heads/main"], agent_main)
        self.assertEqual(self.heads(r, "refs/remotes/operator")["refs/remotes/operator/main"],
                         self.heads(self.op, "refs/heads")["refs/heads/main"])
        self.assertEqual((r / "f").read_text(), "one")
        self.assertEqual([x.name for x in self.ws.iterdir()], ["repo"])     # no spooled bundle left

        # bundle-out: the agent's branches only (no tags, no remote refs), complete
        out = subprocess.run(["sh", "-c", self.script("BUNDLE_OUT_SH"), "sh", "repo"], env=self.env,
                             capture_output=True, check=True).stdout
        b = self.tmp / "out.bundle"
        b.write_bytes(out)
        refs = sorted(l.split()[1] for l in self.git(self.op, "bundle", "list-heads", str(b)).splitlines())
        self.assertEqual(refs, ["refs/heads/dev", "refs/heads/main"])
        self.git(self.op, "bundle", "verify", "-q", str(b))

    def test_refusals(self):
        (self.ws / "plain").mkdir()
        (self.ws / "plain" / "keep").write_text("x")
        p = self.bundle_in(self.op_bundle(), "plain")
        self.assertEqual(p.returncode, 3)
        self.assertIn(b"is not a git repository: refusing", p.stderr)
        self.assertTrue((self.ws / "plain" / "keep").exists())
        os.symlink(self.op, self.ws / "link")
        self.assertEqual(self.bundle_in(self.op_bundle(), "link").returncode, 3)
        p = self.bundle_in(b"")
        self.assertEqual(p.returncode, 3)
        self.assertIn(b"empty bundle", p.stderr)
        p = self.bundle_in(b"garbage\n")
        self.assertEqual(p.returncode, 3)
        self.assertFalse((self.ws / "repo").exists())        # a failed first bundle-in leaves nothing
        self.assertEqual(sorted(x.name for x in self.ws.iterdir()), ["link", "plain"])
        p = subprocess.run(["sh", "-c", self.script("BUNDLE_OUT_SH"), "sh", "plain"], env=self.env,
                           capture_output=True)
        self.assertEqual(p.returncode, 3)


class ConfigSection(unittest.TestCase):
    """config_section, called directly from lib/trellis/gateway.sh."""

    def section(self, text):
        import tempfile
        with tempfile.NamedTemporaryFile("w", suffix=".yaml") as f:
            f.write(text)
            f.flush()
            p = subprocess.run(["bash", "-c", 'source "$1"; config_section "$2"', "bash",
                                str(REPO / "lib" / "trellis" / "gateway.sh"), f.name],
                               capture_output=True, text=True, check=True, env={"PATH": STUB_PATH})
        return p.stdout

    def test_config_section(self):
        text = ("# top comment\nconfig:\n  database:\n    url: x\n\n  # a comment\n  modelCatalog: [{inline: 1}]\n"
                "  logging:\n    format: json\nllm:\n  port: 4000\n")
        self.assertEqual(self.section(text), "  database:\n    url: x\n  logging:\n    format: json\n")
        self.assertEqual(self.section("llm:\n  port: 1\n"), "")
        self.assertEqual(self.section(text.replace("[{inline: 1}]", "[{inline: 2}]")), self.section(text))

    def test_missing_file(self):
        p = subprocess.run(["bash", "-c", 'source "$1"; config_section /nonexistent; echo rc=$?', "bash",
                            str(REPO / "lib" / "trellis" / "gateway.sh")], capture_output=True, text=True)
        self.assertEqual(p.stdout, "rc=0\n")


if __name__ == "__main__":
    unittest.main()
