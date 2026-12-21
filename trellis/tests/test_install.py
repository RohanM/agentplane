"""install.sh's steps, sourced one at a time with stub host commands (it runs nothing when sourced). Never as root,
and only in --check mode, so nothing on the host changes."""
import re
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
        self.bin = Path(tempfile.mkdtemp(prefix="tr-install-bin-"))
        self.data = data_mkdtemp("tr-install-")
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
        # Every install after the first, and --check: the user exists, in its own group trellis-broker
        for groups in ("trellis-broker", "trellis-broker docker-users trelliss"):
            with self.subTest(groups=groups):
                p = self.install_broker(groups)
                self.assertEqual(p.returncode, 0, p.stderr)
                self.assertIn("ok: user exists", p.stdout)
                self.assertIn("would: systemctl enable --now trellis-broker.service", p.stdout)

    def test_refuses_the_docker_or_trellis_group(self):
        for groups in ("trellis-broker docker", "trellis-broker trellis", "trellis"):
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
        self.data = data_mkdtemp("tr-install-")
        self.addCleanup(subprocess.run, ["rm", "-rf", str(self.data)])
        (self.data / "site").mkdir()
        (self.data / "home" / "agents").mkdir(parents=True)

    def agent(self, name, profile):
        d = self.data / "home" / "agents" / name
        d.mkdir()
        (d / "profile").write_text(profile + "\n")

    def check_config(self, repos):
        (self.data / "site" / "site.env").write_text(
            SITE_ENV.replace('GITHUB_REPOS="pergola=acme/pergola"', f'GITHUB_REPOS="{repos}"'))
        script = 'source "$1" --check --site "$2"; TR_HOME=$3; load_site; check_config'
        return subprocess.run(["bash", "-c", script, "_", str(REPO / "install.sh"), str(self.data / "site"),
                               str(self.data / "home")],
                              env={"PATH": "/usr/bin:/bin"}, capture_output=True, text=True, timeout=60)

    def test_a_used_profile_granting_an_unmapped_repo(self):
        self.agent("plain", "pi-web")
        self.assertEqual(self.check_config("other=acme/other").returncode, 0)   # pi-lead unused: fine
        self.agent("lead", "pi-lead")
        p = self.check_config("other=acme/other")
        self.assertEqual(p.returncode, 1)
        self.assertIn("profile pi-lead, used by an agent, grants git on pergola, which isn't in GITHUB_REPOS",
                      p.stderr)
        self.assertEqual(self.check_config("").returncode, 1)
        p = self.check_config("pergola=acme/pergola")
        self.assertEqual(p.returncode, 0, p.stderr)


def tendril_rule(user="tendril", principal="td"):
    """host/sudoers.d/trellis-tendril's rule, rendered as install.sh does: (runas, program, argument regex)."""
    text = (REPO / "host" / "sudoers.d" / "trellis-tendril").read_text()
    text = text.replace("@TENDRIL_USER@", user).replace("@TENDRIL_PRINCIPAL@", principal)
    rules = [l for l in text.splitlines() if l and not l.startswith("#")]
    assert len(rules) == 1, rules
    m = re.fullmatch(rf"{user} ALL=\((\w+)\) NOPASSWD: (\S+) (\^.*\$)", rules[0])
    assert m, rules[0]
    return m.group(1), m.group(2), re.compile(m.group(3)), text


class TendrilSudoers(unittest.TestCase):
    """ADR 0040: Tendril's user may run trellis --as its principal and the agents named with its prefix, for the
    lifecycle subcommands alone (sudo matches the arguments, joined by spaces, against the anchored regex)."""

    def setUp(self):
        self.bin = Path(tempfile.mkdtemp(prefix="tr-install-bin-"))
        self.data = data_mkdtemp("tr-install-")
        self.addCleanup(subprocess.run, ["rm", "-rf", str(self.bin), str(self.data)])
        (self.bin / "id").write_text(FAKE_ID)
        (self.bin / "visudo").write_text("#!/bin/sh\nexit 0\n")
        for f in ("id", "visudo"):
            (self.bin / f).chmod(0o755)
        (self.data / "stub").mkdir()

    def install(self, user, principal="td", groups=None, installed=False):
        env = {"PATH": f"{self.bin}:{STUBS}:/usr/bin:/bin", "STUB_STATE": str(self.data / "stub")}
        if groups is not None:
            env["FAKE_GROUPS"] = groups
        target = self.data / "trellis-tendril"
        if installed:
            target.write_text("old\n")
        script = ('source "$1" --check; TENDRIL_SUDOERS=$2; TENDRIL_USER=$3; TENDRIL_PRINCIPAL=$4; '
                  'install_tendril_sudoers')
        return subprocess.run(["bash", "-c", script, "_", str(REPO / "install.sh"), str(target), user, principal],
                              env=env, capture_output=True, text=True, timeout=30)

    def test_the_rule(self):
        runas, prog, rule, _ = tendril_rule()
        self.assertEqual((runas, prog), ("trellis", "/usr/local/sbin/trellis"))
        self.assertNotRegex(rule.pattern, r"[,:=\\]")      # each would need a backslash in sudoers
        for line in ("--as td spawn t-mid g12", "--as td status --json", "--as td run td-g12 --json",
                     "--as td-g12 spawn pi-web t345", "--as td spawn t-mid g12 --tag goal G-12",
                     "--as td-g12 spawn pi-web t345 --tag task T-345 --tag role fix",
                     "--as td-g12 run td-g12-t345 --json --id r7k2m9", "--as td run td-g12 --json --id r1 --from 42",
                     "--as td-g12 run td-g12-t345 --json --id r1 --from 3 --in proj", "--as td run td-g12 --id r1 --cancel",
                     "--as td run td-g12", "--as td-g12 run td-g12-t345 --json --in proj",
                     "--as td-g12 destroy td-g12-t345", "--as td bundle-in td-g12 proj",
                     "--as td-g12-t345 bundle-out td-g12-t345 proj"):
            with self.subTest(allowed=line):
                self.assertTrue(rule.fullmatch(line))
        for line in ("spawn t-mid g12", "status --json", "--as lead status --json", "--as tdx status --json",
                     "--as td- status --json", "--as xtd-g1 status --json", "--as td notify",
                     "--as td recreate td-g12", "--as td destroy td-g12 --keep-workspace", "--as td status",
                     "--as td run td-g12 --in proj --json", "--as td spawn t-mid", "--as td status --json; id",
                     "--as td --as lead status --json", "--as TD status --json", "--as td  status --json",
                     "--as td spawn t-mid g12 --tag goal=G-12", "--as td spawn t-mid g12 --tag goal",
                     "--as td spawn t-mid g12 --tag Goal G", "--as td spawn t-mid g12 --tag goal G;id",
                     "--as td run td-g12 --tag goal G", "--as td run td-g12 --id r1", "--as td run td-g12 --json --from 2",
                     "--as td run td-g12 --json --id r1 --cancel", "--as td run td-g12 --json --id R1",
                     "--as td run td-g12 --json --id r1 --from x", "--as td run td-g12 --cancel",
                     "--as td run td-g12 --in proj --json --id r1"):
            with self.subTest(refused=line):
                self.assertIsNone(rule.fullmatch(line))

    @unittest.skipUnless(Path("/usr/sbin/visudo").exists(), "no visudo")
    def test_visudo_parses_it(self):
        f = self.data / "sudoers"
        f.write_text(tendril_rule("nobody")[3])
        p = subprocess.run(["/usr/sbin/visudo", "-c", "-f", str(f)], capture_output=True, text=True)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)

    def test_install(self):
        p = self.install("tendril", groups="tendril")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("would: install -m 0440 -o root -g root", p.stdout)
        p = self.install("tendril")   # no such user yet: Tendril's install makes it
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("no user tendril yet", p.stdout)

    def test_refusals(self):
        for groups in ("tendril docker", "tendril trellis"):
            with self.subTest(groups=groups):
                p = self.install("tendril", groups=groups)
                self.assertNotEqual(p.returncode, 0)
                self.assertIn("must be in neither docker nor trellis", p.stderr)
        for user, principal, match in (("Tendril", "td", "isn't a user name"), ("t d", "td", "isn't a user name"),
                                       ("tendril", "", "TENDRIL_PRINCIPAL"), ("tendril", "TD", "TENDRIL_PRINCIPAL"),
                                       ("tendril", "td|.*", "TENDRIL_PRINCIPAL")):
            with self.subTest(user=user, principal=principal):
                p = self.install(user, principal)
                self.assertNotEqual(p.returncode, 0)
                self.assertIn(match, p.stderr)

    def test_unset_removes_it(self):
        p = self.install("", installed=True)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("would: rm -f", p.stdout)
        (self.data / "trellis-tendril").unlink()   # --check removed nothing
        p = self.install("")
        self.assertEqual((p.returncode, p.stdout), (0, ""))


if __name__ == "__main__":
    unittest.main()
