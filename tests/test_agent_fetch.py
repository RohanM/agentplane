"""bin/agent-fetch on scratch git repos (ADR 0020, 0022): checks, ref filter, size cap, quarantine refs."""
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from support import REPO, STUB_PATH

FETCH = str(REPO / "bin" / "agent-fetch")


class AgentFetch(unittest.TestCase):
    def setUp(self):
        if os.geteuid() == 0:
            self.skipTest("agent-fetch refuses to run as root")
        self.tmp = Path(tempfile.mkdtemp(prefix="ap-fetch-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        (self.tmp / "stub").mkdir()
        self.env = {"PATH": STUB_PATH, "HOME": str(self.tmp), "LANG": "C.UTF-8", "GIT_CONFIG_NOSYSTEM": "1",
                    "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.invalid",
                    "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.invalid",
                    "STUB_STATE": str(self.tmp / "stub")}
        # the operator's clone, and the agent's repo with one more commit on main and a feature branch
        self.op = self.tmp / "op"
        self.git(None, "init", "-q", "-b", "main", str(self.op))
        self.commit(self.op, "f", "one", "first")
        self.ag = self.tmp / "agent"
        self.git(None, "clone", "-q", str(self.op), str(self.ag))
        self.commit(self.ag, "f", "two", "agent work")
        self.git(self.ag, "checkout", "-q", "-b", "feature")
        self.commit(self.ag, "g", "x", "feature \x1b[31mred\x1b[0m subject")
        self.git(self.ag, "checkout", "-q", "main")
        self.op_heads = self.refs(self.op, "refs/heads")

    def git(self, cwd, *args, check=True):
        return subprocess.run(["git", *([] if cwd is None else ["-C", str(cwd)]), *args], env=self.env,
                              capture_output=True, text=True, check=check)

    def commit(self, repo, name, content, msg):
        (repo / name).write_text(content)
        self.git(repo, "add", name)
        self.git(repo, "commit", "-q", "-m", msg)

    def refs(self, repo, prefix):
        out = self.git(repo, "for-each-ref", "--format=%(refname) %(objectname)", prefix).stdout
        return dict(line.split() for line in out.splitlines())

    def bundle(self, *revs, name="b.bundle", repo=None):
        p = self.tmp / name
        self.git(repo or self.ag, "bundle", "create", "-q", str(p), *revs)
        return p

    def fetch(self, *args, env=None):
        return subprocess.run([FETCH, *args], cwd=self.op, env={**self.env, **(env or {})},
                              capture_output=True, text=True, timeout=60)

    def refused(self, p, match):
        self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
        self.assertIn(match, p.stderr)
        self.assertEqual(self.refs(self.op, "refs/agents"), {}, "a refused bundle reached refs/agents")
        self.assertEqual(self.refs(self.op, "refs/heads"), self.op_heads)

    def test_good_bundle_lands_in_quarantine(self):
        p = self.fetch("--file", str(self.bundle("--branches")), "dev1")
        self.assertEqual(p.returncode, 0, p.stderr)
        agent = self.refs(self.ag, "refs/heads")
        self.assertEqual(self.refs(self.op, "refs/agents"),
                         {"refs/agents/dev1/main": agent["refs/heads/main"],
                          "refs/agents/dev1/feature": agent["refs/heads/feature"]})
        self.assertEqual(self.refs(self.op, "refs/heads"), self.op_heads)   # never refs/heads
        self.assertEqual(self.refs(self.op, "refs/tags"), {})
        self.assertIn("refs/agents/dev1/main (1 new over main)", p.stdout)
        self.assertIn("refs/agents/dev1/feature (2 new over main)", p.stdout)
        self.assertNotIn("\x1b", p.stdout + p.stderr)                      # control characters stripped
        self.assertIn("feature [31mred[0m subject", p.stdout)

    def test_ref_filter(self):
        self.git(self.ag, "tag", "v1")
        self.refused(self.fetch("--file", str(self.bundle("--branches", "--tags")), "dev1"), "unexpected ref")
        self.git(self.ag, "branch", "a$b")
        self.refused(self.fetch("--file", str(self.bundle("--branches", name="c.bundle")), "dev1"),
                     "unexpected ref")

    def test_incremental_bundle_refused(self):
        self.refused(self.fetch("--file", str(self.bundle("main~1..main")), "dev1"), "not a complete, valid bundle")

    def test_garbage_and_empty(self):
        junk = self.tmp / "junk"
        junk.write_text("not a bundle\n")
        self.refused(self.fetch("--file", str(junk), "dev1"), "not a complete, valid bundle")
        empty = self.tmp / "empty"
        empty.write_text("")
        self.refused(self.fetch("--file", str(empty), "dev1"), "empty bundle")

    def test_fsck_catches_malformed_objects(self):
        tree = self.git(self.ag, "write-tree").stdout.strip()
        bad = subprocess.run(["git", "-C", str(self.ag), "hash-object", "-t", "commit", "-w", "--literally",
                              "--stdin"], input=f"tree {tree}\nauthor bad\ncommitter bad\n\nmsg\n",
                             env=self.env, capture_output=True, text=True, check=True).stdout.strip()
        self.git(self.ag, "branch", "bad", bad)
        self.refused(self.fetch("--file", str(self.bundle("--branches")), "dev1"), "git fsck found bad objects")

    def test_size_cap(self):
        (self.ag / "big").write_bytes(os.urandom(1536 * 1024))     # incompressible: the bundle is > 1 MiB
        self.git(self.ag, "add", "big")
        self.git(self.ag, "commit", "-q", "-m", "big")
        b = self.bundle("--branches")
        self.refused(self.fetch("--file", str(b), "dev1", env={"AGENT_FETCH_MAX_MB": "1"}), "over 1 MiB")
        # from agentctl (sudo stubbed): the stream is cut off at the cap, and refused
        self.refused(self.fetch("dev1", "repo", env={"AGENT_FETCH_MAX_MB": "1", "STUB_SUDO_STDOUT": str(b)}),
                     "over 1 MiB")
        for bad in ("0", "x", "-1", "1000000"):
            with self.subTest(max=bad):
                self.refused(self.fetch("--file", str(b), "dev1", env={"AGENT_FETCH_MAX_MB": bad}),
                             "AGENT_FETCH_MAX_MB")

    def test_via_agentctl(self):
        b = self.bundle("--branches")
        p = self.fetch("dev1", "repo", env={"STUB_SUDO_STDOUT": str(b)})
        self.assertEqual(p.returncode, 0, p.stderr)
        calls = sorted((self.tmp / "stub" / "calls").glob("*.argv"))
        self.assertEqual([c.read_bytes().split(b"\0")[:-1] for c in calls],
                         [[b"sudo", b"-u", b"agentplane", b"agentctl", b"bundle-out", b"dev1", b"repo"]])
        self.assertIn("refs/agents/dev1/main", self.refs(self.op, "refs/agents"))
        p = self.fetch("dev2", "repo", env={"STUB_SUDO_STDOUT": str(b), "STUB_SUDO_RC": "1"})
        self.assertEqual(p.returncode, 1)
        self.assertIn("bundle-out failed", p.stderr)

    def test_argument_checks(self):
        b = str(self.bundle("--branches"))
        cases = [(("--file", b, "Bad"), "invalid agent name"), (("--file", b, "../x"), "invalid agent name"),
                 (("dev1", "Repo"), "invalid repo name"), (("dev1", "a/b"), "invalid repo name"),
                 (("--file", b, "dev1", "--upload-pack=x"), "invalid base"),
                 (("--file", b, "dev1", "nosuchref"), "base isn't a commit"),
                 (("--file", str(self.tmp / "missing"), "dev1"), "no such file"),
                 (("dev1",), "usage"), (("--file", b), "usage")]
        for args, match in cases:
            with self.subTest(args=args):
                self.refused(self.fetch(*args), match)
        self.assertFalse((self.tmp / "stub" / "calls").exists(), "a refused call still ran sudo")

    def test_outside_a_repo(self):
        p = subprocess.run([FETCH, "--file", str(self.bundle("--branches")), "dev1"], cwd=self.tmp,
                           env={**self.env, "GIT_CEILING_DIRECTORIES": str(self.tmp.parent)},
                           capture_output=True, text=True)
        self.assertEqual(p.returncode, 1)
        self.assertIn("inside your own git repository", p.stderr)


if __name__ == "__main__":
    unittest.main()
