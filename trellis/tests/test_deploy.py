"""host/trellis-deploy (ADR 0044): what it deploys and refuses, run against a local git repo and a stand-in for GitHub's
API, and install.sh's install_deploy in --check mode. Never as root, so nothing on the host changes."""
import contextlib
import importlib.machinery
import importlib.util
import io
import subprocess
import tempfile
import unittest
from pathlib import Path

from support import REPO, STUBS, data_mkdtemp


def load_deploy():
    loader = importlib.machinery.SourceFileLoader("trellis_deploy", str(REPO / "host" / "trellis-deploy"))
    spec = importlib.util.spec_from_loader("trellis_deploy", loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


CONFIG = 'REPO=RohanM/trellis\nAPPROVERS="RohanM"\nCHECK=tests\nOPERATOR=rohan\n'


def git(cwd, *args):
    return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.com", *args], cwd=cwd,
                          check=True, capture_output=True, text=True).stdout.strip()


class Parts(unittest.TestCase):
    def setUp(self):
        self.d = load_deploy()

    def test_config(self):
        c = self.d.load_config(CONFIG)
        self.assertEqual(c, {"repo": "RohanM/trellis", "approvers": ["RohanM"], "check": "tests", "operator": "rohan"})
        for bad in ("REPO=trellis\nAPPROVERS=RohanM\nOPERATOR=rohan\n",
                    "REPO=RohanM/trellis\nAPPROVERS=\nOPERATOR=rohan\n",
                    "REPO=RohanM/trellis\nAPPROVERS=RohanM\nOPERATOR=Root;x\n",
                    "REPO=RohanM/trellis\nAPPROVERS=RohanM\n"):
            with self.subTest(bad=bad), self.assertRaises(self.d.Refused):
                self.d.load_config(bad)

    def test_only_an_approvers_merge_counts(self):
        a, b, c, d = "a" * 40, "b" * 40, "c" * 40, "d" * 40
        pulls = {
            a: [{"merged_by": {"login": "RohanM"}, "merge_commit_sha": a}],
            b: [{"merged_by": {"login": "trellis-app[bot]"}, "merge_commit_sha": b}],   # an agent merged it
            c: [],                                                                         # pushed straight to main
            d: [{"merged_by": {"login": "RohanM"}, "merge_commit_sha": a}],               # a PR's commit, not its merge
        }
        self.assertEqual(self.d.unapproved([a, b, c, d], pulls.get, ["RohanM"]), [b, c, d])

    def test_a_tendril_only_commit_needs_no_approver(self):
        a, b, c = "a" * 40, "b" * 40, "c" * 40
        files = {a: ["tendril/src/main.rs", "tendril/docs/host.md"],
                 b: ["tendril/src/main.rs", "trellis/install.sh"],     # touches what runs as root
                 c: ["tendril-evil/x", ".github/workflows/checks.yml"]}
        self.assertEqual(self.d.unapproved([a, b, c], lambda sha: [], ["RohanM"], files.get), [b, c])

    def test_check_passed(self):
        run = {"name": "tests", "status": "completed", "conclusion": "success"}
        self.assertTrue(self.d.check_passed({"check_runs": [run]}, "tests"))
        for other in ({"conclusion": "failure"}, {"status": "in_progress", "conclusion": None}, {"name": "lint"}):
            with self.subTest(other=other):
                self.assertFalse(self.d.check_passed({"check_runs": [dict(run, **other)]}, "tests"))

    def test_add_repo(self):
        site = 'MAX_AGENTS=6\nGITHUB_REPOS="trellis=RohanM/trellis"\nAGENTS="assistant:web"\n'
        new = self.d.add_repo(site, "tendril")
        self.assertEqual(new, 'MAX_AGENTS=6\nGITHUB_REPOS="trellis=RohanM/trellis tendril=RohanM/tendril"\n'
                              'AGENTS="assistant:web"\n')
        self.assertEqual(self.d.add_repo(new, "tendril"), new)
        for name in ("Tendril", "x y", "../etc", "-x"):
            with self.subTest(name=name), self.assertRaises(self.d.Refused):
                self.d.add_repo(site, name)
        with self.assertRaises(self.d.Refused):
            self.d.add_repo('GITHUB_REPOS="a=One/a b=Two/b"\n', "c")

    def test_arguments(self):
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            for argv in (["--force"], ["add-repo"], ["add-repo", "x", "y"], ["--check", "x"]):
                with self.subTest(argv=argv):
                    self.assertEqual(self.d.main(argv), 2)


class Deploy(unittest.TestCase):
    """deploy() end to end: a local repo stands in for GitHub's, a dict for its API."""

    def setUp(self):
        self.d = load_deploy()
        self.tmp = data_mkdtemp("tr-deploy-")
        self.addCleanup(subprocess.run, ["rm", "-rf", str(self.tmp)])
        self.origin = self.tmp / "origin"
        self.origin.mkdir()
        git(self.origin, "init", "-q", "-b", "main")
        self.first = self.commit("one")
        self.d.STATE = self.tmp / "state"
        self.d.STATE.mkdir()
        (self.d.STATE / "deployed").write_text(self.first + "\n")
        self.d.GIT_URL = str(self.origin)
        self.merged = {}      # sha -> login that merged its PR
        self.checks = {}      # sha -> conclusion of "tests"
        self.d.github = self.github
        self.installs = []
        self.d.run_install = lambda src, check, op: self.installs.append((Path(src, "f").read_text(), check)) or True
        self.d.reload = lambda: True
        self.config = self.d.load_config(CONFIG)

    def commit(self, text, path="f"):
        (self.origin / path).parent.mkdir(parents=True, exist_ok=True)
        (self.origin / path).write_text(text)
        git(self.origin, "add", path)
        git(self.origin, "commit", "-q", "-m", text)
        return git(self.origin, "rev-parse", "HEAD")

    def github(self, path):
        parts = path.split("/")
        if parts[3] == "pulls":   # repos/O/R/pulls/N: N is the commit's index in self.merged
            sha = list(self.merged)[int(parts[4])]
            return {"merged_by": {"login": self.merged[sha]}, "merge_commit_sha": sha}
        sha = parts[4]
        if parts[5] == "pulls":
            return [{"number": list(self.merged).index(sha)}] if sha in self.merged else []
        conclusion = self.checks.get(sha)
        return {"check_runs": [{"name": "tests", "status": "completed", "conclusion": conclusion}] if conclusion else []}

    def deploy(self, check=False, before=None):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.d.deploy(self.config, check, before)
        return out.getvalue()

    def deployed(self):
        return (self.d.STATE / "deployed").read_text().strip()

    def test_deploys_main_once_approved_and_checked(self):
        two = self.commit("two")
        self.merged[two] = "RohanM"
        self.checks[two] = "success"
        self.deploy()
        self.assertEqual(self.installs, [("two", False)])
        self.assertEqual(self.deployed(), two)

    def test_deploys_past_an_agents_tendril_only_merge(self):
        two = self.commit("ui fix", "tendril/web/app.ts")
        self.merged[two] = "trellis-app[bot]"
        three = self.commit("three")
        self.merged[three] = "RohanM"
        self.checks[three] = "success"
        self.deploy()
        self.assertEqual(self.deployed(), three)

    def test_check_mode_records_nothing(self):
        two = self.commit("two")
        self.merged[two] = "RohanM"
        self.checks[two] = "success"
        self.deploy(check=True)
        self.assertEqual(self.installs, [("two", True)])
        self.assertEqual(self.deployed(), self.first)

    def test_refuses_what_no_approver_merged(self):
        two = self.commit("two")
        self.merged[two] = "trellis-app[bot]"
        self.checks[two] = "success"
        three = self.commit("three")
        self.checks[three] = "success"
        with self.assertRaisesRegex(self.d.Refused, f"{two[:12]}, {three[:12]}"):
            self.deploy()
        self.assertEqual((self.installs, self.deployed()), ([], self.first))

    def test_refuses_until_the_check_passes(self):
        two = self.commit("two")
        self.merged[two] = "RohanM"
        for conclusion in (None, "failure"):
            self.checks[two] = conclusion
            with self.subTest(conclusion=conclusion), self.assertRaisesRegex(self.d.Refused, "has not passed"):
                self.deploy()
        self.assertEqual(self.installs, [])

    def test_refuses_a_rewritten_main(self):
        git(self.origin, "checkout", "-q", "--orphan", "other")
        other = self.commit("rewritten")
        git(self.origin, "branch", "-q", "-f", "main", other)
        with self.assertRaisesRegex(self.d.Refused, "rewritten"):
            self.deploy()

    def test_nothing_new_reinstalls_main(self):
        self.checks[self.first] = "success"
        self.deploy()
        self.assertEqual(self.installs, [("one", False)])

    def test_add_repo_writes_only_once_the_checks_pass(self):
        written = []
        two = self.commit("two")
        self.merged[two] = "nobody"
        with self.assertRaises(self.d.Refused):
            self.deploy(before=lambda: written.append(1))
        self.assertEqual(written, [])
        self.merged[two] = "RohanM"
        self.checks[two] = "success"
        self.deploy(before=lambda: written.append(1))
        self.assertEqual(written, [1])

    def test_no_record_no_deploy(self):
        (self.d.STATE / "deployed").unlink()
        with self.assertRaisesRegex(self.d.Refused, "operator records"):
            self.deploy()


class InstallDeploy(unittest.TestCase):
    """install.sh's install_deploy, sourced, in --check mode."""

    def setUp(self):
        self.data = data_mkdtemp("tr-install-deploy-")
        self.addCleanup(subprocess.run, ["rm", "-rf", str(self.data)])
        (self.data / "stub").mkdir()

    def install_deploy(self, with_env):
        if with_env:
            (self.data / "deploy.env").write_text(CONFIG)
        else:
            (self.data / "deploy.env").unlink(missing_ok=True)
        env = {"PATH": f"{STUBS}:/usr/sbin:/usr/bin:/bin", "STUB_STATE": str(self.data / "stub")}
        script = ('source "$1" --check; HUMAN_USER=rohan; DEPLOY_ENV=$2/deploy.env; DEPLOY_BIN=$2/bin; '
                  'DEPLOY_SUDOERS=$2/sudoers; install_deploy')
        return subprocess.run(["bash", "-c", script, "_", str(REPO / "install.sh"), str(self.data)],
                              env=env, capture_output=True, text=True, timeout=30)

    def test_installed_only_when_the_site_opts_in(self):
        p = self.install_deploy(True)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn(f"would: install -m 0755 -o root -g root {REPO}/host/trellis-deploy {self.data}/bin", p.stdout)
        self.assertIn(f"{self.data}/sudoers", p.stdout)
        p = self.install_deploy(False)
        self.assertEqual((p.returncode, p.stdout), (0, ""), p.stderr)

    def test_sudoers_rule(self):
        rule = (REPO / "host" / "sudoers.d" / "trellis-deploy").read_text().replace("@OPERATOR@", "rohan")
        f = Path(tempfile.mkdtemp(prefix="tr-sudoers-")) / "rule"
        self.addCleanup(subprocess.run, ["rm", "-rf", str(f.parent)])
        f.write_text(rule)
        p = subprocess.run(["visudo", "-cf", str(f)], capture_output=True, text=True,
                           env={"PATH": "/usr/sbin:/usr/bin:/bin"})
        self.assertEqual(p.returncode, 0, p.stderr + p.stdout)


if __name__ == "__main__":
    unittest.main()
