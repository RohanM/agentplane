"""install.sh's steps, sourced one at a time with stub host commands (it runs nothing when sourced). Never as root,
and only in --check mode, so nothing on the host changes."""
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

from support import REPO, STUBS, data_mkdtemp

# id for install_broker: `id USER` succeeds when $FAKE_GROUPS is set; `id -nG USER` prints it.
FAKE_ID = """#!/usr/bin/env bash
[[ -v FAKE_GROUPS ]] || exit 1
if [[ "$1" == -nG ]]; then echo "$FAKE_GROUPS"; fi
"""


class InstallBroker(unittest.TestCase):
    def setUp(self):
        self.bin = Path(tempfile.mkdtemp(prefix="ap-install-bin-"))
        self.data = data_mkdtemp("ap-install-")
        self.addCleanup(subprocess.run, ["rm", "-rf", str(self.bin), str(self.data)])
        (self.bin / "id").write_text(FAKE_ID)
        (self.bin / "id").chmod(0o755)
        (self.data / "stub").mkdir()

    def install_broker(self, groups=None):
        env = {"PATH": f"{self.bin}:{STUBS}:/usr/bin:/bin", "STUB_STATE": str(self.data / "stub")}
        if groups is not None:
            env["FAKE_GROUPS"] = groups
        script = ('source "$1" --check; BROKER_ENV=$2; NET_MCP_SUBNET=172.30.30.0/24; install_broker')
        return subprocess.run(["bash", "-c", script, "_", str(REPO / "install.sh"), str(self.data / "broker.env")],
                              env=env, capture_output=True, text=True, timeout=30)

    def test_existing_user_in_its_own_group_only(self):
        # Every install after the first, and --check: the user exists, in its own group agentplane-broker
        for groups in ("agentplane-broker", "agentplane-broker docker-users agentplanes"):
            with self.subTest(groups=groups):
                p = self.install_broker(groups)
                self.assertEqual(p.returncode, 0, p.stderr)
                self.assertIn("ok: user exists", p.stdout)
                self.assertIn("would: systemctl enable --now agentplane-broker.service", p.stdout)

    def test_refuses_the_docker_or_agentplane_group(self):
        for groups in ("agentplane-broker docker", "agentplane-broker agentplane", "agentplane"):
            with self.subTest(groups=groups):
                p = self.install_broker(groups)
                self.assertEqual(p.returncode, 1)
                self.assertIn("must be in neither", p.stderr)
                self.assertNotIn("systemctl", p.stdout)

    def test_new_user(self):
        p = self.install_broker()
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("would: useradd --system", p.stdout)
        self.assertFalse((self.data / "broker.env").exists())   # --check changes nothing


if __name__ == "__main__":
    unittest.main()
