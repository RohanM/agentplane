"""install.sh's steps, sourced one at a time with stub host commands (it runs nothing when sourced). Never as root,
and only in --check mode, so nothing on the host changes."""
import subprocess
import tempfile
import unittest
from pathlib import Path

from support import REPO, SITE_ENV, STUBS, data_mkdtemp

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


class CheckConfig(unittest.TestCase):
    """check_config: every profile an agent uses must render, and name only repos GITHUB_REPOS maps (ADR 0032)."""

    def setUp(self):
        self.data = data_mkdtemp("ap-install-")
        self.addCleanup(subprocess.run, ["rm", "-rf", str(self.data)])
        (self.data / "site").mkdir()
        (self.data / "home" / "agents").mkdir(parents=True)

    def agent(self, name, profile):
        d = self.data / "home" / "agents" / name
        d.mkdir()
        (d / "profile").write_text(profile + "\n")

    def check_config(self, repos):
        (self.data / "site" / "site.env").write_text(
            SITE_ENV.replace('GITHUB_REPOS="agentplane=acme/agentplane"', f'GITHUB_REPOS="{repos}"'))
        script = 'source "$1" --check --site "$2"; AP_HOME=$3; load_site; check_config'
        return subprocess.run(["bash", "-c", script, "_", str(REPO / "install.sh"), str(self.data / "site"),
                               str(self.data / "home")],
                              env={"PATH": "/usr/bin:/bin"}, capture_output=True, text=True, timeout=60)

    def test_a_used_profile_granting_an_unmapped_repo(self):
        self.agent("plain", "pi-web")
        self.assertEqual(self.check_config("other=acme/other").returncode, 0)   # pi-lead unused: fine
        self.agent("lead", "pi-lead")
        p = self.check_config("other=acme/other")
        self.assertEqual(p.returncode, 1)
        self.assertIn("profile pi-lead, used by an agent, grants git on agentplane, which isn't in GITHUB_REPOS",
                      p.stderr)
        self.assertEqual(self.check_config("").returncode, 1)
        p = self.check_config("agentplane=acme/agentplane")
        self.assertEqual(p.returncode, 0, p.stderr)


if __name__ == "__main__":
    unittest.main()
