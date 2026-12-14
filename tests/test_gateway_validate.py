"""The rendered gateway config, checked by the pinned agentgateway binary (--validate-only), ADR 0022.

tests/run.sh finds or downloads the binary (versions.env pins it) and passes it in AGENTGATEWAY_BIN; without
it these tests are skipped. The binary runs natively, offline, on a config rendered from fake agents.
"""
import hashlib
import os
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

import yaml

from support import PROFILES, REPO, token

from test_render import EXPECTED_FAILING

BIN = os.environ.get("AGENTGATEWAY_BIN", "")


def pinned_sha256():
    m = re.search(r"^AGENTGATEWAY_SHA256=([0-9a-f]{64})$", (REPO / "versions.env").read_text(), re.M)
    return m.group(1)


@unittest.skipUnless(BIN, "no agentgateway binary (tests/run.sh fetches it; offline or --offline: skipped)")
class GatewayValidate(unittest.TestCase):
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
        p = subprocess.run(["python3", "-I", str(REPO / "bin" / "render.py"), "gateway",
                            str(REPO / "gateway" / "config.template.yaml"), str(d), str(PROFILES)],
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


if __name__ == "__main__":
    unittest.main()
